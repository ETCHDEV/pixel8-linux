/* Records like a video app: camera -> encoder -> mp4. vidcam CAMERA SECONDS FILE */
#include <camera/NdkCameraManager.h>
#include <camera/NdkCameraCaptureSession.h>
#include <camera/NdkCaptureRequest.h>
#include <media/NdkMediaCodec.h>
#include <media/NdkMediaMuxer.h>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <fcntl.h>
#include <thread>
#include <unistd.h>
extern "C" { bool ABinderProcess_setThreadPoolMaxThreadCount(uint32_t); void ABinderProcess_startThreadPool(); }
static void d1(void *, ACameraDevice *) {} static void d2(void *, ACameraDevice *, int e) { printf("device error %d\n", e); } static void s1(void *, ACameraCaptureSession *) {}
int main(int c, char **v)
{
	if (c < 4) return 1; ABinderProcess_setThreadPoolMaxThreadCount(4); ABinderProcess_startThreadPool(); setvbuf(stdout, nullptr, _IOLBF, 0); const int W = 1920, H = 1080; int secs = atoi(v[2]);
	AMediaFormat *f = AMediaFormat_new(); AMediaFormat_setString(f, "mime", "video/avc"); AMediaFormat_setInt32(f, "width", W); AMediaFormat_setInt32(f, "height", H); AMediaFormat_setInt32(f, "bitrate", 8000000); AMediaFormat_setInt32(f, "frame-rate", 30); AMediaFormat_setInt32(f, "i-frame-interval", 1); AMediaFormat_setInt32(f, "color-format", 0x7f000789);
	AMediaCodec *e = AMediaCodec_createEncoderByType("video/avc"); if (!e) { puts("no encoder"); return 1; } int r = AMediaCodec_configure(e, f, nullptr, nullptr, AMEDIACODEC_CONFIGURE_FLAG_ENCODE); ANativeWindow *win = nullptr; int r2 = AMediaCodec_createInputSurface(e, &win); int r3 = AMediaCodec_start(e); char *n = nullptr; AMediaCodec_getName(e, &n); printf("encoder %s: %d %d %d\n", n, r, r2, r3); if (!win) return 1;
	int fd = open(v[3], O_CREAT | O_TRUNC | O_RDWR, 0644); AMediaMuxer *m = AMediaMuxer_new(fd, AMEDIAMUXER_OUTPUT_FORMAT_MPEG_4);
	ACameraManager *mgr = ACameraManager_create(); ACameraDevice_StateCallbacks dc = { nullptr, d1, d2 }; ACameraDevice *dev = nullptr; r = ACameraManager_openCamera(mgr, v[1], &dc, &dev); if (r) { printf("open %d\n", r); return 1; }
	ACaptureSessionOutputContainer *cont; ACaptureSessionOutputContainer_create(&cont); ACaptureSessionOutput *so; ACaptureSessionOutput_create(win, &so); ACaptureSessionOutputContainer_add(cont, so); ACaptureRequest *q; ACameraDevice_createCaptureRequest(dev, TEMPLATE_RECORD, &q); ACameraOutputTarget *t; ACameraOutputTarget_create(win, &t); ACaptureRequest_addTarget(q, t);
	ACameraCaptureSession_stateCallbacks sc = { nullptr, s1, s1, s1 }; ACameraCaptureSession *ses = nullptr; r = ACameraDevice_createCaptureSession(dev, cont, &sc, &ses); r2 = r ? -1 : ACameraCaptureSession_setRepeatingRequest(ses, nullptr, 1, &q, nullptr); printf("session %d, start %d\n", r, r2);
	int track = -1, frames = 0; auto t0 = std::chrono::steady_clock::now(); bool eos = false; int64_t first = -1, last = 0, maxGap = 0;
	while (true) { AMediaCodecBufferInfo i; double el = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(); if (el > secs && !eos) { ACameraCaptureSession_stopRepeating(ses); AMediaCodec_signalEndOfInputStream(e); eos = true; } if (el > secs + 5) { puts("no end"); break; }
		ssize_t k = AMediaCodec_dequeueOutputBuffer(e, &i, 100000); if (k == AMEDIACODEC_INFO_OUTPUT_FORMAT_CHANGED) { AMediaFormat *o = AMediaCodec_getOutputFormat(e); printf("format %s\n", AMediaFormat_toString(o)); track = AMediaMuxer_addTrack(m, o); AMediaMuxer_start(m); continue; } if (k < 0) continue;
		size_t z; uint8_t *p = AMediaCodec_getOutputBuffer(e, k, &z); if (track >= 0 && i.size && !(i.flags & 2)) { AMediaMuxer_writeSampleData(m, track, p, &i); if (first < 0) first = i.presentationTimeUs; else if (i.presentationTimeUs - last > maxGap) maxGap = i.presentationTimeUs - last; last = i.presentationTimeUs; frames++; } AMediaCodec_releaseOutputBuffer(e, k, false); if (i.flags & AMEDIACODEC_BUFFER_FLAG_END_OF_STREAM) break; }
	printf("%d frames, %.1f/s, longest gap %.0f ms\n", frames, frames > 1 ? (frames - 1) * 1e6 / (last - first) : 0, maxGap / 1e3); ACameraCaptureSession_close(ses); ACameraDevice_close(dev); if (track >= 0) AMediaMuxer_stop(m); close(fd); AMediaCodec_stop(e); return frames < 10;
}
