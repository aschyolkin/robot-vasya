"""Проверка двоичного потока _camera без доступа к устройствам."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

CLIENT = Path(__file__).resolve().parents[1]
DEVICE = "/dev/v4l/by-id/test-video-index0"
LIMIT = 256 * 1024

# Подмена только границы V4L2. mmap и запись в pipe остаются настоящими.
FAKE_DEVICE = r"""
#include <assert.h>
#include <fcntl.h>
#include <poll.h>
#include <time.h>
#include <unistd.h>
#include <linux/videodev2.h>

int __real_open(const char *, int, ...);
int __wrap_open(const char *path, int flags, ...) {
    (void)path;
    return __real_open("sample.mjpg", flags);
}

static unsigned count;
int __wrap_poll(struct pollfd *fds, nfds_t n, int timeout) {
    assert(n >= 1 && timeout > 0 && timeout <= 3000);
    if (count == 3) return 0;
    fds[0].revents = POLLIN;
    return 1;
}

int __wrap_ioctl(int fd, unsigned long request, void *arg) {
    struct v4l2_buffer *buf = arg;
    switch (request) {
    case VIDIOC_S_FMT: {
        struct v4l2_format *fmt = arg;
        assert(fmt->type == V4L2_BUF_TYPE_VIDEO_CAPTURE);
        assert(fmt->fmt.pix.pixelformat == V4L2_PIX_FMT_MJPEG);
        assert(fmt->fmt.pix.width == 640 && fmt->fmt.pix.height == 480);
        break;
    }
    case VIDIOC_S_PARM: {
        struct v4l2_streamparm *params = arg;
        struct v4l2_fract t = params->parm.capture.timeperframe;
        assert(t.numerator == 1 && t.denominator == 10);
        break;
    }
    case VIDIOC_REQBUFS: {
        struct v4l2_requestbuffers *req = arg;
        assert(req->memory == V4L2_MEMORY_MMAP);
        req->count = 1;
        break;
    }
    case VIDIOC_QUERYBUF:
        buf->length = lseek(fd, 0, SEEK_END);
        break;
    case VIDIOC_DQBUF:
        buf->bytesused = lseek(fd, 0, SEEK_END);
        if (count++ == 0) buf->flags = V4L2_BUF_FLAG_ERROR;
        break;
    case VIDIOC_QBUF:
    case VIDIOC_STREAMON:
    case VIDIOC_STREAMOFF:
        break;
    default:
        return -1;
    }
    return 0;
}
"""


@unittest.skipUnless(sys.platform == "linux" and shutil.which(os.getenv("CC", "gcc")),
                     "Для теста _camera нужны Linux и компилятор C")
class CameraTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.work = Path(tmp.name)
        cls.binary = cls.work / "_camera"
        (cls.work / "fake.c").write_text(FAKE_DEVICE)
        subprocess.run(
            [
                os.getenv("CC", "gcc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                str(CLIENT / "native/camera.c"), "fake.c", "-o", cls.binary,
                "-Wl,--wrap=open,--wrap=ioctl,--wrap=poll",
            ],
            cwd=cls.work, check=True, timeout=15,
        )

    def capture(self, frame: bytes, path: str = DEVICE) -> subprocess.CompletedProcess:
        (self.work / "sample.mjpg").write_bytes(frame)
        return subprocess.run(
            [self.binary, path], cwd=self.work, capture_output=True, timeout=5,
            env={**os.environ, "LC_ALL": "C"},
        )

    def test_framing_skips_error_buffer_and_stops_on_timeout(self) -> None:
        for size in (513, LIMIT):
            with self.subTest(size=size):
                jpeg = b"\xff\xd8" + b"x" * (size - 4) + b"\xff\xd9"
                result = self.capture(jpeg)
                self.assertEqual(result.stdout, (size.to_bytes(4, "big") + jpeg) * 2)
                self.assertEqual(result.returncode, 1)
                self.assertIn(b"timed out", result.stderr)
                self.assertNotIn(jpeg, result.stderr)

    def test_invalid_frames_are_skipped(self) -> None:
        for frame in (b"\xff", b"\xff\xd8secret", b"secret\xff\xd9",
                      b"\xff\xd8" + b"x" * (LIMIT - 3) + b"\xff\xd9"):
            with self.subTest(size=len(frame)):
                result = self.capture(frame)
                self.assertEqual(result.stdout, b"")
                self.assertIn(b"timed out", result.stderr)
                self.assertNotIn(b"secret", result.stderr)

    def test_closed_pipe_is_normal_shutdown(self) -> None:
        (self.work / "sample.mjpg").write_bytes(b"\xff\xd8test\xff\xd9")
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        with os.fdopen(write_fd, "wb") as pipe:
            result = subprocess.run(
                [self.binary, DEVICE], cwd=self.work, stdout=pipe, stderr=subprocess.PIPE, timeout=5,
            )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")

    def test_only_stable_capture_path_is_accepted(self) -> None:
        for path in ("/dev/video0", DEVICE[:-1] + "1", "/dev/v4l/by-id/../test-video-index0"):
            with self.subTest(path=path):
                result = self.capture(b"test", path)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(path.encode(), result.stderr)
