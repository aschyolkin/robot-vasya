// Один процесс на камеру. stdout содержит только длины (uint32 BE) и JPEG.
#define _POSIX_C_SOURCE 200809L
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <linux/videodev2.h>

enum { BUFFERS = 4, MAX_FRAME = 256 * 1024, TIMEOUT_MS = 3000 };
struct mapping {
    const unsigned char *data;
    size_t length;
};

static int camera_path(const char *path) {
    const char prefix[] = "/dev/v4l/by-id/";
    const char suffix[] = "-video-index0";
    if (strncmp(path, prefix, sizeof(prefix) - 1)) return 0;
    const char *name = path + sizeof(prefix) - 1;
    size_t len = strlen(name);
    return len >= sizeof(suffix) && !strchr(name, '/') &&
           !strcmp(name + len - (sizeof(suffix) - 1), suffix);
}

static int configure(int fd) {
    struct v4l2_format fmt = {
        .type = V4L2_BUF_TYPE_VIDEO_CAPTURE,
        .fmt.pix = {.width = 640, .height = 480, .pixelformat = V4L2_PIX_FMT_MJPEG,
                    .field = V4L2_FIELD_ANY},
    };
    if (ioctl(fd, VIDIOC_S_FMT, &fmt) < 0) return -1;
    if (fmt.fmt.pix.pixelformat != V4L2_PIX_FMT_MJPEG ||
        fmt.fmt.pix.width != 640 || fmt.fmt.pix.height != 480) {
        errno = ENOTSUP;
        return -1;
    }
    struct v4l2_streamparm params = {
        .type = fmt.type, .parm.capture.timeperframe = {1, 10},
    };
    if (ioctl(fd, VIDIOC_S_PARM, &params) < 0) return -1;
    struct v4l2_fract interval = params.parm.capture.timeperframe;
    if (!interval.numerator || interval.denominator != 10ULL * interval.numerator)
        fprintf(stderr, "camera: negotiated interval %u/%u s\n",
                interval.numerator, interval.denominator);
    return 0;
}

static int start(int fd, struct mapping *maps) {
    struct v4l2_requestbuffers req = {
        .type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP, .count = BUFFERS,
    };
    if (ioctl(fd, VIDIOC_REQBUFS, &req) < 0) return -1;
    if (!req.count || req.count > BUFFERS) {
        errno = ENOBUFS;
        return -1;
    }
    for (unsigned i = 0; i < req.count; i++) {
        struct v4l2_buffer buf = {.type = req.type, .memory = req.memory, .index = i};
        if (ioctl(fd, VIDIOC_QUERYBUF, &buf) < 0) return -1;
        void *data = mmap(NULL, buf.length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, buf.m.offset);
        if (data == MAP_FAILED) return -1;
        maps[i] = (struct mapping){data, buf.length};
        if (ioctl(fd, VIDIOC_QBUF, &buf) < 0) return -1;
    }
    return ioctl(fd, VIDIOC_STREAMON, &req.type);
}

static int write_all(const void *data, size_t size) {
    const unsigned char *p = data;
    while (size) {
        ssize_t n = write(STDOUT_FILENO, p, size);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        p += n;
        size -= n;
    }
    return 0;
}

static int64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int capture(int fd, const struct mapping *maps) {
    struct pollfd fds[] = {{.fd = fd, .events = POLLIN}, {.fd = STDOUT_FILENO}};
    int64_t deadline = now_ms() + TIMEOUT_MS;
    for (;;) {
        int64_t remaining = deadline - now_ms();
        int ready = remaining > 0 ? poll(fds, 2, remaining) : 0;
        if (ready < 0 && errno == EINTR) continue;
        if (ready < 0) return -1;
        if (!ready) {
            errno = ETIMEDOUT;
            return -1;
        }
        if (fds[1].revents & (POLLERR | POLLHUP)) return 0;
        if (!(fds[0].revents & POLLIN)) {
            errno = EIO;
            return -1;
        }
        struct v4l2_buffer buf = {
            .type = V4L2_BUF_TYPE_VIDEO_CAPTURE, .memory = V4L2_MEMORY_MMAP,
        };
        if (ioctl(fd, VIDIOC_DQBUF, &buf) < 0) {
            if (errno == EAGAIN || errno == EINTR) continue;
            return -1;
        }
        uint32_t size = buf.bytesused;
        if (buf.index >= BUFFERS || !maps[buf.index].length || size > maps[buf.index].length) {
            errno = EIO;
            return -1;
        }
        const unsigned char *jpeg = maps[buf.index].data;
        if (!(buf.flags & V4L2_BUF_FLAG_ERROR) && size >= 4 && size <= MAX_FRAME &&
            jpeg[0] == 0xff && jpeg[1] == 0xd8 && jpeg[size - 2] == 0xff && jpeg[size - 1] == 0xd9) {
            uint32_t header = htonl(size);
            if (write_all(&header, sizeof(header)) || write_all(jpeg, size))
                return errno == EPIPE ? 0 : -1;
            deadline = now_ms() + TIMEOUT_MS;
        }
        if (ioctl(fd, VIDIOC_QBUF, &buf) < 0) return -1;
    }
}

int main(int argc, char **argv) {
    if (argc != 2 || !camera_path(argv[1])) {
        fputs("usage: _camera /dev/v4l/by-id/<camera>-video-index0\n", stderr);
        return 2;
    }
    signal(SIGPIPE, SIG_IGN);
    int fd = open(argv[1], O_RDWR | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) {
        perror("camera open");
        return 1;
    }
    struct mapping maps[BUFFERS] = {0};
    int status = 1;
    if (configure(fd) < 0) {
        perror("camera configure");
    } else if (start(fd, maps) < 0) {
        perror("camera start");
    } else {
        if (capture(fd, maps) < 0) perror("camera capture");
        else status = 0;
        enum v4l2_buf_type type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        ioctl(fd, VIDIOC_STREAMOFF, &type);
    }
    for (int i = 0; i < BUFFERS; i++)
        if (maps[i].length) munmap((void *)maps[i].data, maps[i].length);
    close(fd);
    return status;
}
