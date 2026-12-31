/* Uses the cameras of Android like an app: ndkcam [seconds per case] [only camera]. Nothing is stored. */
#include <camera/NdkCameraManager.h>
#include <camera/NdkCameraDevice.h>
#include <camera/NdkCameraCaptureSession.h>
#include <camera/NdkCaptureRequest.h>
#include <camera/NdkCameraMetadataTags.h>
#include <media/NdkImageReader.h>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <vector>
using namespace std::chrono;
static void ms(int n) { std::this_thread::sleep_for(milliseconds(n)); }
struct Out { int w, h, fmt; AImageReader *r = nullptr; ANativeWindow *win = nullptr; ACaptureSessionOutput *so = nullptr; ACameraOutputTarget *t = nullptr; std::atomic<int> n{0}, bad{0}, luma{-1}; std::atomic<long> bytes{0}; std::mutex m; };
static void onImage(void *c, AImageReader *r)
{
	Out *o = (Out *)c; std::lock_guard l(o->m); AImage *i = nullptr; if (AImageReader_acquireNextImage(r, &i) || !i) return;
	uint8_t *d = nullptr; int len = 0; int e = AImage_getPlaneData(i, 0, &d, &len); if (e || !d) { o->bad++; }
	else if (o->fmt == AIMAGE_FORMAT_JPEG) { o->bytes = len; if (len < 1000 || d[0] != 0xff || d[1] != 0xd8 || d[len - 2] != 0xff || d[len - 1] != 0xd9) o->bad++; }
	else { int s = 0; AImage_getPlaneRowStride(i, 0, &s); long sum = 0; int k = 0; for (int y = 0; y < o->h; y += 16) for (int x = 0; x < o->w; x += 16) sum += d[y * s + x], k++; o->luma = sum / k; }
	o->n++; AImage_delete(i);
}
static std::atomic<int> okRes, failRes, devErr; static std::atomic<int> aeState, afState; static std::atomic<long> expo; static std::atomic<int> iso; static std::atomic<int> cropW;
static void done(void *, ACameraCaptureSession *, ACaptureRequest *, const ACameraMetadata *m)
{ okRes++; ACameraMetadata_const_entry e; if (!ACameraMetadata_getConstEntry(m, ACAMERA_CONTROL_AE_STATE, &e)) aeState = e.data.u8[0]; if (!ACameraMetadata_getConstEntry(m, ACAMERA_CONTROL_AF_STATE, &e)) afState = e.data.u8[0]; if (!ACameraMetadata_getConstEntry(m, ACAMERA_SENSOR_EXPOSURE_TIME, &e)) expo = e.data.i64[0]; if (!ACameraMetadata_getConstEntry(m, ACAMERA_SENSOR_SENSITIVITY, &e)) iso = e.data.i32[0]; if (!ACameraMetadata_getConstEntry(m, ACAMERA_SCALER_CROP_REGION, &e)) cropW = e.data.i32[2]; }
static void fail(void *, ACameraCaptureSession *, ACaptureRequest *, ACameraCaptureFailure *) { failRes++; }
static void dis(void *, ACameraDevice *) { devErr++; } static void err(void *, ACameraDevice *, int e) { printf("  DEVICE ERROR %d\n", e); devErr++; }
static void st(void *, ACameraCaptureSession *) {}
extern "C" { bool ABinderProcess_setThreadPoolMaxThreadCount(uint32_t); void ABinderProcess_startThreadPool(); }
int main(int c, char **v)
{
	ABinderProcess_setThreadPoolMaxThreadCount(4); ABinderProcess_startThreadPool(); setvbuf(stdout, nullptr, _IOLBF, 0); double secs = c > 1 ? atof(v[1]) : 2; int only = c > 2 ? atoi(v[2]) : -1; int problems = 0;
	ACameraManager *mgr = ACameraManager_create(); ACameraIdList *ids = nullptr; ACameraManager_getCameraIdList(mgr, &ids); printf("%d cameras\n", ids ? ids->numCameras : -1); if (!ids) return 1;
	struct S { int w, h, f; }; const int Y = AIMAGE_FORMAT_YUV_420_888, J = AIMAGE_FORMAT_JPEG;
	for (int ci = 0; ci < ids->numCameras; ci++) {
		if (only >= 0 && ci != only) continue; const char *id = ids->cameraIds[ci];
		ACameraMetadata *ch = nullptr; ACameraManager_getCameraCharacteristics(mgr, id, &ch); ACameraMetadata_const_entry e; int mw = 0, mh = 0, aw = 0, ah = 0;
		if (!ACameraMetadata_getConstEntry(ch, ACAMERA_SCALER_AVAILABLE_STREAM_CONFIGURATIONS, &e)) for (unsigned k = 0; k + 3 < e.count; k += 4) if (e.data.i32[k] == J && e.data.i32[k + 1] * e.data.i32[k + 2] > mw * mh) mw = e.data.i32[k + 1], mh = e.data.i32[k + 2];
		if (!ACameraMetadata_getConstEntry(ch, ACAMERA_SENSOR_INFO_ACTIVE_ARRAY_SIZE, &e)) aw = e.data.i32[2], ah = e.data.i32[3];
		ACameraDevice_StateCallbacks dc = { nullptr, dis, err }; ACameraDevice *dev = nullptr; auto t0 = steady_clock::now(); int r = ACameraManager_openCamera(mgr, id, &dc, &dev);
		printf("camera %s: largest %dx%d, array %dx%d, open %d in %.0f ms\n", id, mw, mh, aw, ah, r, duration<double, std::milli>(steady_clock::now() - t0).count()); if (r) { problems++; continue; }
		std::vector<std::vector<S>> cases = { { { 1440, 1080, Y }, { mw, mh, J } }, { { 1920, 1080, Y }, { 1920, 1080, Y }, { 1920, 1080, J } }, { { 1280, 720, Y }, { 640, 480, Y }, { mw, mh, J } }, { { 640, 480, Y }, { 1600, 1200, J } }, { { 176, 144, Y } }, { { mw, mh, Y } } };
		for (auto &cs : cases) {
			std::vector<std::unique_ptr<Out>> outs; ACaptureSessionOutputContainer *cont; ACaptureSessionOutputContainer_create(&cont); ACaptureRequest *rep = nullptr, *still = nullptr; ACameraDevice_createCaptureRequest(dev, TEMPLATE_PREVIEW, &rep); ACameraDevice_createCaptureRequest(dev, TEMPLATE_STILL_CAPTURE, &still);
			std::string name; for (auto &s : cs) { auto o = std::make_unique<Out>(); o->w = s.w; o->h = s.h; o->fmt = s.f; AImageReader_new(s.w, s.h, s.f, 4, &o->r); AImageReader_ImageListener l = { o.get(), onImage }; AImageReader_setImageListener(o->r, &l); AImageReader_getWindow(o->r, &o->win); ACaptureSessionOutput_create(o->win, &o->so); ACaptureSessionOutputContainer_add(cont, o->so); ACameraOutputTarget_create(o->win, &o->t); ACaptureRequest_addTarget(s.f == J ? still : rep, o->t); name += std::to_string(s.w) + "x" + std::to_string(s.h) + (s.f == J ? " photo  " : "  "); outs.push_back(std::move(o)); }
			ACameraCaptureSession_stateCallbacks sc = { nullptr, st, st, st }; ACameraCaptureSession *ses = nullptr; okRes = failRes = 0; int e1 = ACameraDevice_createCaptureSession(dev, cont, &sc, &ses); ACameraCaptureSession_captureCallbacks cb = {}; cb.onCaptureCompleted = done; cb.onCaptureFailed = fail;
			int e2 = e1 ? -1 : ACameraCaptureSession_setRepeatingRequest(ses, &cb, 1, &rep, nullptr); ms(700); int n0 = outs[0]->n; auto t = steady_clock::now(); bool hasJ = cs.back().f == J; int shots = 0;
			if (hasJ && !e1) { for (int k = 0; k < 2; k++) { ACameraCaptureSession_capture(ses, &cb, 1, &still, nullptr); shots++; ms(secs * 400); } } ms(secs * 1000 - (hasJ ? secs * 800 : 0)); double dt = duration<double>(steady_clock::now() - t).count(); double fps = (outs[0]->n - n0) / dt;
			std::string extra; int l0 = outs[0]->luma, x0 = expo / 1000 * iso;
			if (&cs == &cases[0] && !e1) { /* zoom and exposure */
				int32_t crop[4] = { aw / 4, ah / 4, aw / 2, ah / 2 }; ACaptureRequest_setEntry_i32(rep, ACAMERA_SCALER_CROP_REGION, 4, crop); int32_t ev = -6; ACaptureRequest_setEntry_i32(rep, ACAMERA_CONTROL_AE_EXPOSURE_COMPENSATION, 1, &ev); ACameraCaptureSession_setRepeatingRequest(ses, &cb, 1, &rep, nullptr); ms(1500);
				char b[200]; snprintf(b, sizeof b, " | zoom 2x crop %d, -2 EV: luma %d->%d exposure*iso x%.1f", (int)cropW, l0, (int)outs[0]->luma, x0 ? (double)(expo / 1000 * iso) / x0 : 0); extra = b;
				uint8_t trig = ACAMERA_CONTROL_AF_TRIGGER_START, afm = ACAMERA_CONTROL_AF_MODE_AUTO; ACameraMetadata_const_entry q; bool af = !ACameraMetadata_getConstEntry(ch, ACAMERA_CONTROL_AF_AVAILABLE_MODES, &q) && q.count > 1;
				if (af) { ACaptureRequest_setEntry_u8(rep, ACAMERA_CONTROL_AF_MODE, 1, &afm); ACameraCaptureSession_setRepeatingRequest(ses, &cb, 1, &rep, nullptr); ms(150); ACaptureRequest_setEntry_u8(rep, ACAMERA_CONTROL_AF_TRIGGER, 1, &trig); ACameraCaptureSession_capture(ses, &cb, 1, &rep, nullptr); trig = 0; ACaptureRequest_setEntry_u8(rep, ACAMERA_CONTROL_AF_TRIGGER, 1, &trig); ACameraCaptureSession_setRepeatingRequest(ses, &cb, 1, &rep, nullptr); int w = 0; for (; w < 40 && afState != 4 && afState != 5; w++) ms(100); snprintf(b, sizeof b, ", focus state %d after %.1f s", (int)afState, w / 10.0); extra += b; }
			}
			for (int k = 0; hasJ && !e1 && k < 40 && outs.back()->n < shots; k++) ms(50); /* in the dark a photo takes its time */
			const int lost = failRes; /* those that are cancelled below do not count */
			int bad = 0; std::string got; for (auto &o : outs) { bad += o->bad; got += std::to_string(o->n) + " "; }
			auto ta = steady_clock::now(); if (ses) { ACameraCaptureSession_abortCaptures(ses); ACameraCaptureSession_close(ses); } double stopMs = duration<double, std::milli>(steady_clock::now() - ta).count();
			bool good = !e1 && !e2 && fps > 11 && !bad && !lost && (!hasJ || outs.back()->n == shots); if (!good) problems++;
			if (e1 || e2) printf("  session %d, repeat %d\n", e1, e2); printf("  %-4s %-42s %5.1f/s, images %s, luma %d, photo %ld kB, ae %d, failed %d, stop %.0f ms%s\n", good ? "ok" : "BAD", name.c_str(), fps, got.c_str(), (int)outs[0]->luma, hasJ ? outs.back()->bytes / 1024 : 0, (int)aeState, lost, stopMs, extra.c_str());
			ms(150); ACaptureRequest_free(rep); ACaptureRequest_free(still); ACaptureSessionOutputContainer_free(cont); for (auto &o : outs) { ACameraOutputTarget_free(o->t); ACaptureSessionOutput_free(o->so); AImageReader_setImageListener(o->r, nullptr); std::lock_guard l(o->m); AImageReader_delete(o->r); }
		}
		ACameraDevice_close(dev); ACameraMetadata_free(ch);
	}
	int fails = 0; auto t = steady_clock::now(); for (int i = 0; i < 9; i++) { ACameraDevice_StateCallbacks dc = { nullptr, dis, err }; ACameraDevice *d = nullptr; if (ACameraManager_openCamera(mgr, ids->cameraIds[i % ids->numCameras], &dc, &d)) fails++; else ACameraDevice_close(d); }
	printf("9 times open and close: %d failed, %.0f ms each\n%d problems\n", fails, duration<double, std::milli>(steady_clock::now() - t).count() / 9, problems + fails); return problems + fails;
}
