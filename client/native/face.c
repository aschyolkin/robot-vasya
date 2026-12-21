// Поворот и увеличение слоя головы. Каждая полоса использует свои три строки
// вместо промежуточных полноразмерных изображений. Формат координат 16.16.
#include <stdint.h>
#include <string.h>

enum { LIMIT = 2048, ONE = 65536 };
typedef uint32_t Pixel;

static inline Pixel mix(Pixel a, Pixel b, unsigned f) {
    if (a == b) return a;
    Pixel result = 0;
    for (int shift = 0; shift < 32; shift += 8) {
        unsigned u = (a >> shift) & 255, v = (b >> shift) & 255;
        result |= ((u * (ONE - f) + v * f) >> 16) << shift;
    }
    return result;
}

static inline Pixel sample(const Pixel *src, int stride, int w, int h, int x, int y) {
    int i = x >> 16, j = y >> 16;
    if (i < -1 || j < -1 || i >= w || j >= h) return 0;
    int left = i < 0 ? 0 : i, top = j < 0 ? 0 : j;
    int right = i == w - 1 ? i : i + 1, bottom = j == h - 1 ? j : j + 1;
    const Pixel *a = src + top * stride, *b = src + bottom * stride;
    unsigned fx = x & 65535, fy = y & 65535;
    // Граничные пиксели повторяют правила rotozoom в Pygame 2.6.1.
    Pixel upper = j < 0 ? a[left] : mix(a[left], a[right], fx);
    Pixel lower = i < 0 ? mix(a[left], b[right], fx) : mix(b[left], b[right], fx);
    if (j == h - 1) lower = a[right];
    return mix(upper, lower, fy);
}

static inline int coordinate(int pos, int from, int to) {
    return from == to ? pos * ONE : (int64_t)pos * (from - 1) * ONE / to;
}

int face_transform_v1(const Pixel *src, int pitch, int w, int h, int c, int s,
                      int rw, int rh, Pixel *dst, int width, int height, int threads) {
    if (!src || !dst || pitch < 0 || pitch % 4 || pitch > 65536 ||
        w < 2 || h < 2 || w > LIMIT || h > LIMIT || pitch / 4 < w ||
        rw < 2 || rh < 2 || width < rw || height < rh || width > LIMIT || height > LIMIT ||
        c < -ONE || c > ONE || s < -ONE || s > ONE || threads < 1 || threads > 4) return 0;

    int xs[LIMIT];
    for (int x = 0; x < width; ++x) xs[x] = coordinate(x, rw, width);

    #pragma omp parallel num_threads(threads)
    {
        Pixel rotated[LIMIT], lines[2][LIMIT];
        int last = -1;
        #pragma omp for schedule(static)
        for (int y = 0; y < height; ++y) {
            int pos = coordinate(y, rh, height), row = pos >> 16;
            int next = row + (height != rh);
            if (last < row) last = row - 1;
            while (last < next) {
                ++last;
                int dx = w * (ONE / 2) - c * (rw / 2) - s * (last - rh / 2);
                int dy = h * (ONE / 2) - s * (rw / 2) + c * (last - rh / 2);
                for (int x = 0; x < rw; ++x, dx += c, dy += s)
                    rotated[x] = sample(src, pitch / 4, w, h, dx, dy);

                Pixel *line = lines[last % 2];
                if (width == rw) {
                    memcpy(line, rotated, width * sizeof(Pixel));
                } else {
                    for (int x = 0; x < width; ++x) {
                        int i = xs[x] >> 16;
                        line[x] = mix(rotated[i], rotated[i + 1], xs[x] & 65535);
                    }
                }
            }
            for (int x = 0; x < width; ++x)
                dst[y * width + x] = mix(lines[row % 2][x], lines[next % 2][x], pos & 65535);
        }
    }
    return 1;
}
