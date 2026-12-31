/* Lists the cameras and takes N frames from one of them: lctest [index] [frames] [w] [h] */
#include <libcamera/libcamera.h>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <thread>
using namespace libcamera; using namespace std::chrono;
static std::atomic<int> done, bad; static Camera *cam; static std::atomic<bool> run;
static void complete(Request *r)
{
	if (r->status() == Request::RequestCancelled) return;
	for (auto &[s, b] : r->buffers()) if (b->metadata().status != FrameMetadata::FrameSuccess) bad++;
	done++;
	if (run) { r->reuse(Request::ReuseBuffers); cam->queueRequest(r); }
}
int main(int c, char **v)
{
	CameraManager m; int e = m.start(); printf("start %d, %zu cameras\n", e, m.cameras().size());
	for (auto &k : m.cameras()) printf("  %s\n", k->id().c_str());
	size_t i = c > 1 ? atoi(v[1]) : 0; int n = c > 2 ? atoi(v[2]) : 30; if (i >= m.cameras().size()) return 1;
	{
	auto k = m.cameras()[i]; cam = k.get(); if (k->acquire()) { puts("busy"); return 1; }
	auto cfg = k->generateConfiguration({ StreamRole::Viewfinder }); auto &sc = cfg->at(0);
	sc.pixelFormat = PixelFormat::fromString("NV12"); if (c > 4) sc.size = Size(atoi(v[3]), atoi(v[4]));
	int va = cfg->validate(); e = k->configure(cfg.get()); printf("camera %zu: %s, validate %d configure %d\n", i, sc.toString().c_str(), va, e); if (e) return 1;
	FrameBufferAllocator a(k); e = a.allocate(sc.stream()); printf("buffers %d\n", e); if (e < 0) return 1;
	std::vector<std::unique_ptr<Request>> q; for (auto &b : a.buffers(sc.stream())) { auto r = k->createRequest(); r->addBuffer(sc.stream(), b.get()); q.push_back(std::move(r)); }
	k->requestCompleted.connect(complete); run = true; auto t = steady_clock::now(); e = k->start(); for (auto &r : q) k->queueRequest(r.get());
	while (done < n && steady_clock::now() - t < 12s) std::this_thread::sleep_for(20ms);
	run = false; double s = duration<double>(steady_clock::now() - t).count(); k->stop(); printf("start %d, %d frames in %.2f s = %.1f/s, bad %d\n", e, (int)done, s, done / s, (int)bad);
	q.clear(); a.free(sc.stream()); k->release();
	}
	m.stop(); return 0;
}
