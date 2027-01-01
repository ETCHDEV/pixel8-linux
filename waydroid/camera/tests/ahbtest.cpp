/* Which picture buffers can a program in Android read and write? Fills, checks after sending the buffer to a second handle. */
#include <android/hardware_buffer.h>
#include <sys/socket.h>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <chrono>
static void t(const char *n, uint32_t w, uint32_t h, uint32_t f, uint64_t u)
{
	AHardwareBuffer_Desc d = { w, h, 1, f, u, 0, 0, 0 }, o = {}; AHardwareBuffer *b = nullptr, *c = nullptr;
	int e = AHardwareBuffer_allocate(&d, &b); if (e) { printf("%-26s %5ux%-5u alloc %d\n", n, w, h, e); return; }
	AHardwareBuffer_describe(b, &o);
	/* like the app: get it over a socket, which imports it again */
	int s[2]; socketpair(AF_UNIX, SOCK_SEQPACKET, 0, s); int e1 = AHardwareBuffer_sendHandleToUnixSocket(b, s[0]), e2 = AHardwareBuffer_recvHandleFromUnixSocket(s[1], &c);
	AHardwareBuffer_Planes p = {}; int e3 = AHardwareBuffer_lockPlanes(b, AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN, -1, nullptr, &p); size_t len = f == AHARDWAREBUFFER_FORMAT_BLOB ? w : (size_t)w * h;
	if (!e3 && p.planes[0].data) { for (uint32_t y = 0; y < h; y++) memset((char *)p.planes[0].data + (size_t)y * (p.planes[0].rowStride ?: w), 0x5a, w); }
	int uv = e3 || p.planeCount < 3 ? 0 : (int)((char *)p.planes[2].data - (char *)p.planes[1].data); long off = e3 || p.planeCount < 3 ? 0 : (char *)p.planes[1].data - (char *)p.planes[0].data;
	if (!e3) AHardwareBuffer_unlock(b, nullptr);
	void *v = nullptr; int e4 = c ? AHardwareBuffer_lock(c, AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN, -1, nullptr, &v) : -99; bool ok = !e4 && v && ((uint8_t *)v)[0] == 0x5a && ((uint8_t *)v)[len - 1] == 0x5a; if (!e4) AHardwareBuffer_unlock(c, nullptr);
	printf("%-26s %5ux%-5u stride %u send %d/%d lock %d planes %u row %u pix %u cb-off %ld cr-cb %d | second %d data %s\n", n, w, h, o.stride, e1, e2, e3, p.planeCount, p.planes[0].rowStride, p.planeCount > 1 ? p.planes[1].pixelStride : 0, off, uv, e4, ok ? "good" : "BAD");
	if (c) AHardwareBuffer_release(c); AHardwareBuffer_release(b);
}
int main()
{
	const uint64_t rw = AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN | AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN, cam = 0x20000, tex = AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE, enc = AHARDWAREBUFFER_USAGE_VIDEO_ENCODE;
	const uint32_t yuv = AHARDWAREBUFFER_FORMAT_Y8Cb8Cr8_420, blob = AHARDWAREBUFFER_FORMAT_BLOB;
	for (uint32_t n : { 4000u, 4096u, 65536u, 1000000u, 20000000u }) t("photo", n, 1, blob, rw | cam);
	uint32_t s[][2] = { { 640, 480 }, { 1280, 720 }, { 1440, 1080 }, { 1920, 1080 }, { 176, 144 }, { 720, 480 }, { 800, 600 }, { 1600, 1200 }, { 4000, 3000 }, { 4032, 3024 } };
	for (auto &x : s) t("picture", x[0], x[1], yuv, rw | cam);
	t("preview", 1920, 1080, yuv, rw | cam | tex); t("preview", 1440, 1080, yuv, rw | cam | tex); t("video", 1920, 1080, yuv, rw | cam | tex | enc);
	t("preview, no CPU use", 1920, 1080, yuv, cam | tex); t("preview 0x22", 1920, 1080, 0x22, rw | cam | tex);
}
