// SPDX-License-Identifier: Apache-2.0
#include "session.h"
#include "log.h"
#include "status.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <fcntl.h>
#include <linux/dma-buf.h>
#include <linux/dma-heap.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/system_properties.h>

#include <libcamera/control_ids.h>
#include <libcamera/formats.h>
#include <libyuv/planar_functions.h>
#include <libyuv/scale.h>
#include <libyuv/scale_uv.h>

#include "jpeg/exif.h"		/* of libcamera's Android layer */

using aidl::android::hardware::common::fmq::MQDescriptor;
using aidl::android::hardware::common::fmq::SynchronizedReadWrite;
using aidl::android::hardware::graphics::common::BufferUsage;
using aidl::android::hardware::graphics::common::Dataspace;
using aidl::android::hardware::graphics::common::PixelFormat;
using libcamera::Rectangle;
using libcamera::Size;
using ndk::ScopedAStatus;
namespace controls = libcamera::controls;

namespace {

/* Of these the camera has some, and the photos that are being compressed hold others */
constexpr unsigned int kPictures = 8;
/* So many buffers of a stream may be on their way */
constexpr int kMaxBuffers = 4;
constexpr auto kPatience = std::chrono::milliseconds(2000);
/* About the time that a sensor needs to send a whole picture, in ns */
constexpr int64_t kReadout = 25000000;

constexpr int64_t kUsage = int64_t(BufferUsage::CAMERA_OUTPUT) | int64_t(BufferUsage::CPU_WRITE_OFTEN) |
			   int64_t(BufferUsage::CPU_READ_OFTEN);

bool waitFence(int fd)
{
	pollfd p = { fd, POLLIN, 0 };
	int ret;

	if (fd < 0)
		return true;
	do {
		ret = poll(&p, 1, 1000);
	} while (ret < 0 && (errno == EINTR || errno == EAGAIN));
	return ret > 0 && !(p.revents & (POLLERR | POLLNVAL));
}

/*
 * Red stays before blue. Much smaller ones are first cut in half, which is fast
 * and takes every pixel into account. Otherwise fine lines flicker.
 */
int scalePicture(Nv21 in, uint8_t *y, uint32_t strideY, uint8_t *vu, uint32_t strideVu, uint32_t w, uint32_t h,
		 std::vector<uint8_t> &halves)
{
	size_t used = 0;
	int ret = 0;

	/* All halves together are smaller than this, and it must not move in between */
	halves.resize(size_t(in.width) * in.height / 2 + 4096);
	while (in.width >= w * 2 && in.height >= h * 2 && in.width >= 8 && in.height >= 8) {
		const uint32_t hw = in.width / 4 * 2, hh = in.height / 4 * 2;
		const Nv21 half = { &halves[used], &halves[used + size_t(hw) * hh], hw, hw, hw, hh };

		ret |= libyuv::ScalePlane(in.y, in.strideY, hw * 2, hh * 2, const_cast<uint8_t *>(half.y), hw, hw, hh, libyuv::kFilterBox);
		ret |= libyuv::UVScale(in.vu, in.strideVu, hw, hh, const_cast<uint8_t *>(half.vu), hw, hw / 2, hh / 2, libyuv::kFilterBox);
		used += size_t(hw) * hh * 3 / 2;
		in = half;
	}
	ret |= libyuv::ScalePlane(in.y, in.strideY, in.width, in.height, y, strideY, w, h, libyuv::kFilterBilinear);
	ret |= libyuv::UVScale(in.vu, in.strideVu, in.width / 2, in.height / 2, vu, strideVu, w / 2, h / 2, libyuv::kFilterBilinear);
	return ret;
}

std::string property(const char *name)
{
	char value[PROP_VALUE_MAX] = {};

	__system_property_get(name, value);
	return value;
}

/* The camera cannot tell the flicker of a lamp, but where the phone is says enough */
bool mainsIs60()
{
	static const char *const k60[] = { "America/", "Asia/Seoul", "Asia/Taipei", "Asia/Manila", "Asia/Riyadh",
					   "Pacific/Honolulu", "Pacific/Guam", "US/", "Canada/" };
	static const char *const k50[] = { "America/Argentina", "America/Buenos", "America/Santiago", "America/Punta",
					   "America/Montevideo", "America/Asuncion", "America/La_Paz", "America/Jamaica",
					   "America/Martinique", "America/Guadeloupe", "America/Cayenne", "America/Nuuk" };
	const std::string zone = property("persist.sys.timezone");
	auto starts = [&](const char *with) { return zone.rfind(with, 0) == 0; };

	return std::any_of(std::begin(k60), std::end(k60), starts) && std::none_of(std::begin(k50), std::end(k50), starts);
}

template<typename T>
T entry(const ::CameraMetadata &m, uint32_t tag, T fallback)
{
	camera_metadata_ro_entry_t e;

	if (!m.getEntry(tag, &e) || !e.count)
		return fallback;
	if constexpr (std::is_same_v<T, uint8_t>)
		return e.data.u8[0];
	else if constexpr (std::is_same_v<T, int64_t>)
		return e.data.i64[0];
	else
		return e.data.i32[0];
}

} /* namespace */

void copyKnown(const camera_metadata_t *in, ::CameraMetadata &out)
{
	for (size_t i = 0; i < get_camera_metadata_entry_count(in); i++) {
		camera_metadata_ro_entry_t e;

		if (get_camera_metadata_ro_entry(in, i, &e) || get_camera_metadata_tag_type(e.tag) != e.type ||
		    !e.count || out.hasEntry(e.tag))
			continue;
		switch (e.type) {
		case TYPE_BYTE: out.addEntry(e.tag, e.data.u8, e.count); break;
		case TYPE_INT32: out.addEntry(e.tag, e.data.i32, e.count); break;
		case TYPE_FLOAT: out.addEntry(e.tag, e.data.f, e.count); break;
		case TYPE_INT64: out.addEntry(e.tag, e.data.i64, e.count); break;
		case TYPE_DOUBLE: out.addEntry(e.tag, e.data.d, e.count); break;
		case TYPE_RATIONAL: out.addEntry(e.tag, e.data.r, e.count); break;
		}
	}
}

void toAidl(const ::CameraMetadata &in, device::CameraMetadata *out)
{
	const camera_metadata_t *m = in.getMetadata();
	const size_t size = m ? get_camera_metadata_compact_size(m) : 0;
	std::vector<uint64_t> aligned((size + 7) / 8);

	out->metadata.clear();
	if (!size || !copy_camera_metadata(aligned.data(), aligned.size() * 8, m))
		return;
	const uint8_t *data = reinterpret_cast<const uint8_t *>(aligned.data());
	out->metadata.assign(data, data + size);
}

/* -------- the library -------- */

namespace {

/* libcamera allows only one manager, and the last one takes a moment to go */
std::mutex libraryLock;
std::condition_variable libraryGone;
bool libraryExists = false;

} /* namespace */

std::shared_ptr<Library> Library::get()
{
	static std::weak_ptr<Library> shared;
	std::unique_lock l(libraryLock);

	if (auto p = shared.lock())
		return p;
	libraryGone.wait(l, [] { return !libraryExists; });
	libraryExists = true;

	auto p = std::shared_ptr<Library>(new Library, [](Library *old) {
		delete old;
		{
			std::lock_guard l(libraryLock);
			libraryExists = false;
		}
		libraryGone.notify_all();
	});
	const int ret = p->manager_.start();
	if (ret) {
		ALOGE("libcamera does not start: %d", ret);
		l.unlock();	/* for the deleter */
		return nullptr;
	}
	p->started_ = true;
	shared = p;
	return p;
}

Library::~Library()
{
	if (started_)
		manager_.stop();
}

/* -------- calls of Android -------- */

Session::Session(const CameraInfo &info, std::shared_ptr<Library> library, std::shared_ptr<libcamera::Camera> camera,
		 std::shared_ptr<device::ICameraDeviceCallback> callback)
	: info_(info), library_(std::move(library)), camera_(std::move(camera)), callback_(std::move(callback))
{
	camera_->requestCompleted.connect(this, &Session::onComplete);
	captureThread_ = std::thread(&Session::captureLoop, this);
	jpegThread_ = std::thread(&Session::jpegLoop, this);
}

Session::~Session()
{
	close();
}

ScopedAStatus Session::close()
{
	std::lock_guard call(callLock_);

	if (closed_.exchange(true))
		return ScopedAStatus::ok();
	stopCamera();
	{
		std::lock_guard l(workLock_);
		quit_ = true;
	}
	work_.notify_all();
	captureThread_.join();
	/* The first one makes work for the second */
	{
		std::lock_guard l(workLock_);
		quitPhotos_ = true;
	}
	work_.notify_all();
	jpegThread_.join();
	camera_->requestCompleted.disconnect(this);
	releasePictures();
	buffers_.clear();
	config_.reset();
	camera_->release();
	camera_.reset();
	library_.reset();
	return ScopedAStatus::ok();
}

/* Cancels what the camera has, and waits until Android got everything back */
bool Session::stopCamera()
{
	{
		std::lock_guard l(cameraLock_);
		if (running_)
			camera_->stop();
		running_ = false;
	}

	std::unique_lock l(workLock_);
	return done_.wait_for(l, kPatience, [this] { return !pending_; });
}

ScopedAStatus Session::flush()
{
	if (closed_)
		return failed(Status::INTERNAL_ERROR);
	/* What comes in the meantime fails too */
	flushing_++;
	const bool done = stopCamera();
	flushing_--;
	if (!done)
		ALOGE("the pictures do not come back");
	return ScopedAStatus::ok();
}

ScopedAStatus Session::configureStreams(const device::StreamConfiguration &in, std::vector<device::HalStream> *out)
{
	std::lock_guard call(callLock_);

	if (closed_)
		return failed(Status::INTERNAL_ERROR);

	/* Look at all of it before anything is changed */
	std::map<int32_t, Stream> streams;
	std::vector<Size> sizes;
	unsigned int photos = 0;
	for (const device::Stream &s : in.streams) {
		const Size size(s.width, s.height);
		const bool jpeg = s.format == PixelFormat::BLOB;

		if (s.streamType != device::StreamType::OUTPUT || s.rotation != device::StreamRotation::ROTATION_0 ||
		    !s.physicalCameraId.empty() ||
		    (!jpeg && s.format != PixelFormat::YCBCR_420_888 && s.format != PixelFormat::IMPLEMENTATION_DEFINED))
			return failed(Status::ILLEGAL_ARGUMENT);
		photos += jpeg;
		streams[s.id] = { size, jpeg };
		sizes.push_back(size);
	}
	if (streams.empty() || photos > 1 || in.operationMode != device::StreamConfigurationMode::NORMAL_MODE)
		return failed(Status::ILLEGAL_ARGUMENT);

	/* Android sets this one up when an app is done, and never asks for a picture */
	const bool idle = in.streams.size() == 1 && in.streams[0].format == PixelFormat::IMPLEMENTATION_DEFINED &&
			  in.streams[0].usage == BufferUsage::COMPOSER_OVERLAY;
	Size size;
	if (!idle) {
		for (const Size &s : sizes)
			if (!info_.offers(s))
				return failed(Status::ILLEGAL_ARGUMENT);
		size = info_.captureSize(sizes);
		if (size.isNull())
			return failed(Status::ILLEGAL_ARGUMENT);
	}

	if (!stopCamera()) {
		ALOGE("the old pictures do not come back");
		return failed(Status::INTERNAL_ERROR);
	}
	configured_ = false;
	settings_.reset();
	std::erase_if(buffers_, [&](const auto &b) { return !streams.count(b.first.first); });
	streams_ = streams;

	if (!idle && (!config_ || config_->at(0).size != size || pictures_.empty())) {
		releasePictures();
		auto config = camera_->generateConfiguration({ libcamera::StreamRole::Viewfinder });
		if (!config || config->empty())
			return failed(Status::INTERNAL_ERROR);
		config->at(0).pixelFormat = libcamera::formats::NV21;
		config->at(0).size = size;
		config->at(0).bufferCount = kPictures;
		/* As the sensor is mounted, Android turns the picture itself */
		if (auto o = libcamera::orientationFromRotation((360 - info_.orientation) % 360))
			config->orientation = *o;
		if (config->validate() == libcamera::CameraConfiguration::Invalid || config->at(0).size != size ||
		    config->at(0).pixelFormat != libcamera::formats::NV21) {
			ALOGE("the camera does not do %s", size.toString().c_str());
			return failed(Status::ILLEGAL_ARGUMENT);
		}
		if (int ret = camera_->configure(config.get())) {
			ALOGE("cannot set up the camera: %d", ret);
			return failed(Status::INTERNAL_ERROR);
		}
		config_ = std::move(config);
		if (!mapPictures())
			return failed(Status::INTERNAL_ERROR);
	}
	configured_ = !idle;

	for (const device::Stream &s : in.streams) {
		const bool own = s.format == PixelFormat::IMPLEMENTATION_DEFINED;
		device::HalStream h;

		h.id = s.id;
		/* With the other name the buffers can be read by the CPU as what they are */
		h.overrideFormat = own ? PixelFormat::YCBCR_420_888 : s.format;
		/* What the image processor makes, whatever a video would like */
		h.overrideDataSpace = own ? Dataspace::JFIF : s.dataSpace;
		h.producerUsage = BufferUsage(kUsage);
		h.consumerUsage = BufferUsage(0);
		h.maxBuffers = kMaxBuffers;
		h.supportOffline = false;
		out->push_back(std::move(h));
	}
	if (!idle)
		ALOGI("%zu streams from %s", in.streams.size(), config_->at(0).toString().c_str());
	return ScopedAStatus::ok();
}

ScopedAStatus Session::constructDefaultRequestSettings(device::RequestTemplate type, device::CameraMetadata *out)
{
	auto it = info_.templates.find(int(type));

	if (closed_)
		return failed(Status::INTERNAL_ERROR);
	if (it == info_.templates.end())
		return failed(Status::ILLEGAL_ARGUMENT);
	toAidl(it->second, out);
	return ScopedAStatus::ok();
}

/* Without queues the metadata goes along with the calls. It is small. */
ScopedAStatus Session::getCaptureRequestMetadataQueue(MQDescriptor<int8_t, SynchronizedReadWrite> *)
{
	return ScopedAStatus::ok();
}

ScopedAStatus Session::getCaptureResultMetadataQueue(MQDescriptor<int8_t, SynchronizedReadWrite> *)
{
	return ScopedAStatus::ok();
}

ScopedAStatus Session::isReconfigurationRequired(const device::CameraMetadata &, const device::CameraMetadata &, bool *out)
{
	*out = false;
	return ScopedAStatus::ok();
}

ScopedAStatus Session::signalStreamFlush(const std::vector<int32_t> &, int32_t)
{
	return ScopedAStatus::ok();
}

ScopedAStatus Session::repeatingRequestEnd(int32_t, const std::vector<int32_t> &)
{
	return ScopedAStatus::ok();
}

ScopedAStatus Session::switchToOffline(const std::vector<int32_t> &, device::CameraOfflineSessionInfo *,
				       std::shared_ptr<device::ICameraOfflineSession> *)
{
	return failed(Status::INTERNAL_ERROR);
}

ScopedAStatus Session::processCaptureRequest(const std::vector<device::CaptureRequest> &requests,
					     const std::vector<device::BufferCache> &remove, int32_t *done)
{
	std::lock_guard call(callLock_);

	*done = 0;
	for (const device::BufferCache &b : remove)
		buffers_.erase({ b.streamId, b.bufferId });
	if (closed_)
		return failed(Status::INTERNAL_ERROR);
	if (!configured_)
		return failed(Status::ILLEGAL_ARGUMENT);

	for (const device::CaptureRequest &r : requests) {
		ScopedAStatus status = processOne(r);
		if (!status.isOk())
			return status;
		(*done)++;
	}
	return ScopedAStatus::ok();
}

ScopedAStatus Session::processOne(const device::CaptureRequest &r)
{
	if (r.outputBuffers.empty() || r.fmqSettingsSize || r.inputBuffer.streamId != -1 ||
	    !r.physicalCameraSettings.empty())
		return failed(Status::ILLEGAL_ARGUMENT);

	/* Without settings, those of the last request stay */
	if (!r.settings.metadata.empty()) {
		std::vector<uint64_t> aligned((r.settings.metadata.size() + 7) / 8);
		memcpy(aligned.data(), r.settings.metadata.data(), r.settings.metadata.size());
		const auto *m = reinterpret_cast<const camera_metadata_t *>(aligned.data());
		/* It comes from Android's camera server, which has checked it, but is newer than this code */
		if (r.settings.metadata.size() < 64 || get_camera_metadata_size(m) > r.settings.metadata.size())
			return failed(Status::ILLEGAL_ARGUMENT);
		auto known = std::make_shared<::CameraMetadata>(128, 4096);
		copyKnown(m, *known);
		settings_ = known;
	}
	if (!settings_)
		return failed(Status::ILLEGAL_ARGUMENT);

	auto frame = std::make_unique<Frame>();
	frame->number = r.frameNumber;
	frame->settings = settings_;
	for (const device::StreamBuffer &b : r.outputBuffers) {
		auto stream = streams_.find(b.streamId);
		const std::pair key(b.streamId, b.bufferId);

		if (stream == streams_.end() || !b.bufferId)
			return failed(Status::ILLEGAL_ARGUMENT);
		if (!b.buffer.fds.empty()) {
			auto buffer = GraphicBuffer::import(b.buffer);
			if (!buffer || buffer->isBlob() != stream->second.jpeg ||
			    (!stream->second.jpeg && (buffer->width() != stream->second.size.width ||
						      buffer->height() != stream->second.size.height)))
				return failed(Status::ILLEGAL_ARGUMENT);
			buffers_[key] = buffer;
		}
		auto buffer = buffers_.find(key);
		if (buffer == buffers_.end())
			return failed(Status::ILLEGAL_ARGUMENT);

		Output o;
		o.stream = b.streamId;
		o.bufferId = b.bufferId;
		o.size = stream->second.size;
		o.jpeg = stream->second.jpeg;
		o.buffer = buffer->second;
		if (!b.acquireFence.fds.empty())
			o.fence = b.acquireFence.fds[0].dup();
		frame->outputs.push_back(std::move(o));
	}

	/* From here on it is Android's to get back, with an error if need be */
	{
		std::unique_lock l(workLock_);
		auto free = [this] {
			return std::find_if(pictures_.begin(), pictures_.end(), [](const Picture &p) { return p.free; });
		};
		if (!work_.wait_for(l, kPatience, [&] { return free() != pictures_.end(); })) {
			ALOGE("no picture comes back from the camera");
			return failed(Status::INTERNAL_ERROR);
		}
		auto picture = free();
		picture->free = false;
		frame->picture = picture - pictures_.begin();
		pending_++;
	}

	frame->request = camera_->createRequest();
	libcamera::Request *request = frame->request.get();
	libcamera::ControlList start(controls::controls);
	bool ok = request && !request->addBuffer(config_->at(0).stream(), pictures_[frame->picture].buffer);
	if (ok) {
		toControls(*frame->settings, request->controls());
		if (auto limits = request->controls().get(controls::FrameDurationLimits))
			start.set(controls::FrameDurationLimits, *limits);
	}

	std::lock_guard l(cameraLock_);
	if (flushing_)
		ok = false;
	if (ok && !running_) {
		int ret = camera_->start(&start);
		if (ret)
			ALOGE("the camera does not start: %d", ret);
		running_ = ok = !ret;
	}
	{
		std::lock_guard w(workLock_);
		if (ok) {
			captures_[request] = std::move(frame);
		} else {
			frame->failed = true;
			captured_.push_back(std::move(frame));
		}
	}
	if (ok) {
		int ret = camera_->queueRequest(request);
		if (ret) {
			ALOGE("the camera does not take a request: %d", ret);
			std::lock_guard w(workLock_);
			auto node = captures_.extract(request);
			if (node) {
				node.mapped()->failed = true;
				captured_.push_back(std::move(node.mapped()));
			}
		}
	}
	work_.notify_all();
	return ScopedAStatus::ok();
}

/* -------- the pictures of the camera -------- */

/*
 * The memory that the camera hands out is not cached, and the CPU reads it many
 * times slower. That of the system is, and the camera can write to it as well.
 */
bool Session::allocateOwn()
{
	const libcamera::StreamConfiguration &c = config_->at(0);
	const uint32_t luma = c.stride * c.size.height;
	const int heap = open("/dev/dma_heap/system", O_RDWR | O_CLOEXEC);

	if (heap < 0)
		return false;
	for (unsigned int i = 0; i < c.bufferCount; i++) {
		dma_heap_allocation_data data = {};

		data.len = std::max(c.frameSize, luma + luma / 2);
		data.fd_flags = O_RDWR | O_CLOEXEC;
		if (ioctl(heap, DMA_HEAP_IOCTL_ALLOC, &data)) {
			ALOGW("no memory of the system: %s", strerror(errno));
			ownBuffers_.clear();
			break;
		}
		const libcamera::SharedFD fd(libcamera::UniqueFD(data.fd));
		const libcamera::FrameBuffer::Plane planes[] = { { fd, 0, luma }, { fd, luma, luma / 2 } };
		ownBuffers_.push_back(std::make_unique<libcamera::FrameBuffer>(planes));
	}
	::close(heap);
	return !ownBuffers_.empty();
}

bool Session::mapPictures()
{
	const libcamera::StreamConfiguration &c = config_->at(0);

	if (!allocateOwn()) {
		allocator_ = std::make_unique<libcamera::FrameBufferAllocator>(camera_);
		int count = allocator_->allocate(c.stream());
		if (count <= 0) {
			ALOGE("no memory for the pictures: %d", count);
			return false;
		}
	}

	std::lock_guard l(workLock_);
	for (const auto &buffer : allocator_ ? allocator_->buffers(c.stream()) : ownBuffers_) {
		const auto planes = buffer->planes();
		Picture p;

		if (planes.size() != 2 || planes[0].fd.get() < 0)
			return false;
		p.buffer = buffer.get();
		p.length = lseek(planes[0].fd.get(), 0, SEEK_END);
		void *m = mmap(nullptr, p.length, PROT_READ, MAP_SHARED, planes[0].fd.get(), 0);
		if (m == MAP_FAILED) {
			ALOGE("cannot map a picture: %s", strerror(errno));
			return false;
		}
		p.base = static_cast<uint8_t *>(m);
		p.view = { p.base + planes[0].offset, p.base + planes[1].offset, c.stride, c.stride,
			   c.size.width, c.size.height };
		pictures_.push_back(p);
	}
	return true;
}

/* The camera must have stopped */
void Session::releasePictures()
{
	std::lock_guard l(workLock_);

	for (Picture &p : pictures_)
		munmap(p.base, p.length);
	pictures_.clear();
	if (allocator_ && config_)
		allocator_->free(config_->at(0).stream());
	allocator_.reset();
	ownBuffers_.clear();
}

/* In a thread of libcamera, which has other things to do */
void Session::onComplete(libcamera::Request *request)
{
	{
		std::lock_guard l(workLock_);
		auto node = captures_.extract(request);
		if (!node)
			return;
		captured_.push_back(std::move(node.mapped()));
	}
	work_.notify_all();
}

/* -------- from the camera to Android -------- */

void Session::captureLoop()
{
	std::unique_lock l(workLock_);

	while (true) {
		work_.wait(l, [this] { return quit_ || !captured_.empty(); });
		if (captured_.empty())
			return;
		auto frame = std::move(captured_.front());
		captured_.pop_front();
		l.unlock();
		finishFrame(std::move(frame));
		l.lock();
	}
}

/* Compressing takes longer than the time between two pictures, so the preview does not wait for it */
void Session::jpegLoop()
{
	std::unique_lock l(workLock_);

	while (true) {
		work_.wait(l, [this] { return quitPhotos_ || !photos_.empty(); });
		if (photos_.empty())
			return;
		auto frame = std::move(photos_.front());
		photos_.pop_front();
		const Picture &picture = pictures_[frame->picture];
		l.unlock();

		std::vector<Output *> outputs;
		for (Output &o : frame->outputs) {
			if (!o.jpeg)
				continue;
#ifdef TIMING
			const auto t0 = std::chrono::steady_clock::now();
#endif
			o.ok = !flushing_ && writeJpeg(picture.view, o, *frame);
#ifdef TIMING
			ALOGI("TIMING photo %s: %.0f ms", o.size.toString().c_str(), std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count());
#endif
			if (!o.ok)
				notifyError(frame->number, o.stream, device::ErrorCode::ERROR_BUFFER);
			outputs.push_back(&o);
		}
		endRead(picture);
		send(frame->number, outputs, nullptr);
		release(std::move(frame));
		l.lock();
	}
}

/* The picture is free again, and Android has everything back */
void Session::release(std::unique_ptr<Frame> frame)
{
	const size_t picture = frame->picture;

	frame.reset();
	{
		std::lock_guard l(workLock_);
		pictures_[picture].free = true;
		pending_--;
	}
	work_.notify_all();
	done_.notify_all();
}

void Session::finishFrame(std::unique_ptr<Frame> frame)
{
	libcamera::Request *request = frame->request.get();
	std::vector<Output *> outputs;
	bool photo = false;

	const Picture *picture;
	{
		std::lock_guard l(workLock_);
		picture = &pictures_[frame->picture];
	}

	const libcamera::FrameMetadata &meta = picture->buffer->metadata();
	if (frame->failed || request->status() != libcamera::Request::RequestComplete ||
	    meta.status != libcamera::FrameMetadata::FrameSuccess) {
		if (!frame->failed && request->status() != libcamera::Request::RequestCancelled)
			ALOGW("picture %d is lost", frame->number);
		notifyError(frame->number, -1, device::ErrorCode::ERROR_REQUEST);
		for (Output &o : frame->outputs)
			outputs.push_back(&o);
		send(frame->number, outputs, nullptr);
		release(std::move(frame));
		return;
	}

	const libcamera::ControlList &got = request->metadata();
	const int64_t exposure = got.get(controls::ExposureTime).value_or(0) * 1000LL;
	/* The camera gives the end of the picture, Android wants the start of the exposure */
	const int64_t timestamp = std::max<int64_t>(got.get(controls::SensorTimestamp).value_or(meta.timestamp) -
						    kReadout - exposure, lastTimestamp_ + 1);
	lastTimestamp_ = timestamp;
	notifyShutter(frame->number, timestamp, exposure);

	const int fd = picture->buffer->planes()[0].fd.get();
	dma_buf_sync sync = { .flags = DMA_BUF_SYNC_START | DMA_BUF_SYNC_READ };
	ioctl(fd, DMA_BUF_IOCTL_SYNC, &sync);

	for (Output &o : frame->outputs) {
		if (o.jpeg) {
			photo = true;
			continue;
		}
#ifdef TIMING
		const auto t0 = std::chrono::steady_clock::now();
#endif
		o.ok = writeYuv(picture->view, o);
#ifdef TIMING
		static double sum; static int n; static uint32_t last;
		if (last != o.size.width) { last = o.size.width; sum = n = 0; }
		sum += std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
		if (++n == 12) { ALOGI("TIMING %s from %ux%u: %.1f ms", o.size.toString().c_str(), picture->view.width, picture->view.height, sum / n); }
#endif
		if (!o.ok)
			notifyError(frame->number, o.stream, device::ErrorCode::ERROR_BUFFER);
		outputs.push_back(&o);
	}
	if (!photo)
		endRead(*picture);

	::CameraMetadata result(128, 4096);
	resultMetadata(*frame, timestamp, result);
	send(frame->number, outputs, &result);

	if (!photo) {
		release(std::move(frame));
		return;
	}
	{
		std::lock_guard l(workLock_);
		photos_.push_back(std::move(frame));
	}
	work_.notify_all();
}

void Session::endRead(const Picture &picture)
{
	dma_buf_sync sync = { .flags = DMA_BUF_SYNC_END | DMA_BUF_SYNC_READ };

	ioctl(picture.buffer->planes()[0].fd.get(), DMA_BUF_IOCTL_SYNC, &sync);
}

bool Session::writeYuv(const Nv21 &in, Output &out)
{
	GraphicBuffer &b = *out.buffer;
	const uint32_t w = b.width(), h = b.height();

	if (!waitFence(out.fence.get())) {
		ALOGE("a buffer of stream %d is not ready", out.stream);
		return false;
	}
	out.fence.set(-1);
	if (!b.begin())
		return false;

	const Rectangle part = middle({ in.width, in.height }, { w, h });
	const uint8_t *y = in.y + size_t(part.y) * in.strideY + part.x;
	const uint8_t *vu = in.vu + size_t(part.y / 2) * in.strideVu + part.x;
	int ret = 0;

	if (part.width == w && part.height == h) {
		libyuv::CopyPlane(y, in.strideY, b.plane(0), b.stride(0), w, h);
		libyuv::SwapUVPlane(vu, in.strideVu, b.plane(1), b.stride(1), w / 2, h / 2);
	} else {
		scratch_.resize(size_t(w) * (h / 2));
		ret = scalePicture({ y, vu, in.strideY, in.strideVu, part.width, part.height }, b.plane(0), b.stride(0),
				   scratch_.data(), w, w, h, planes_);
		libyuv::SwapUVPlane(scratch_.data(), w, b.plane(1), b.stride(1), w / 2, h / 2);
	}
	b.end();
	return !ret;
}

bool Session::writeJpeg(const Nv21 &in, Output &out, const Frame &frame)
{
	struct Trailer {		/* CameraBlob */
		int32_t id;
		int32_t size;
	};
	const ::CameraMetadata &settings = *frame.settings;
	const libcamera::ControlList &got = frame.request->metadata();
	GraphicBuffer &b = *out.buffer;
	std::vector<uint8_t> smaller;
	Nv21 picture = in;

	const Rectangle part = middle({ in.width, in.height }, out.size);
	picture.y += size_t(part.y) * in.strideY + part.x;
	picture.vu += size_t(part.y / 2) * in.strideVu + part.x;
	picture.width = part.width;
	picture.height = part.height;

	auto scale = [](const Nv21 &from, uint32_t w, uint32_t h, std::vector<uint8_t> &to) {
		std::vector<uint8_t> planes;

		to.resize(size_t(w) * h * 3 / 2);
		scalePicture(from, to.data(), w, to.data() + size_t(w) * h, w, w, h, planes);
		return Nv21{ to.data(), to.data() + size_t(w) * h, w, w, w, h };
	};
	if (part.width != out.size.width || part.height != out.size.height)
		picture = scale(picture, out.size.width, out.size.height, smaller);

	Exif exif;
	exif.setMake(property("ro.product.manufacturer"));
	exif.setModel(property("ro.product.model"));
	exif.setOrientation(entry<int32_t>(settings, ANDROID_JPEG_ORIENTATION, 0));
	exif.setSize(out.size);
	exif.setTimestamp(time(nullptr), std::chrono::milliseconds(0));
	exif.setExposureTime(got.get(controls::ExposureTime).value_or(0) * 1000ULL);
	exif.setAperture(info_.aperture);
	exif.setFocalLength(info_.focalLength);
	exif.setISO(std::clamp(std::lround(got.get(controls::AnalogueGain).value_or(1.0f) *
					   got.get(controls::DigitalGain).value_or(1.0f) * 100), 1L, 65535L));
	exif.setFlash(Exif::FlashNotPresent);
	exif.setWhiteBalance(Exif::Auto);

	camera_metadata_ro_entry_t e;
	if (settings.getEntry(ANDROID_JPEG_GPS_TIMESTAMP, &e) && e.count)
		exif.setGPSDateTimestamp(e.data.i64[0]);
	if (settings.getEntry(ANDROID_JPEG_GPS_COORDINATES, &e) && e.count == 3)
		exif.setGPSLocation(e.data.d);
	if (settings.getEntry(ANDROID_JPEG_GPS_PROCESSING_METHOD, &e) && e.count)
		exif.setGPSMethod(std::string(e.data.u8, e.data.u8 + strnlen(reinterpret_cast<const char *>(e.data.u8), e.count)));

	if (settings.getEntry(ANDROID_JPEG_THUMBNAIL_SIZE, &e) && e.count == 2 && e.data.i32[0] >= 64 && e.data.i32[1] >= 64 &&
	    e.data.i32[0] <= 512 && e.data.i32[1] <= 512) {
		std::vector<uint8_t> tiny, thumbnail(60000);
		Nv21 source = picture;
		const uint32_t w = e.data.i32[0] & ~1, h = e.data.i32[1] & ~1;
		const Rectangle p = middle({ source.width, source.height }, { w, h });

		source.y += size_t(p.y) * source.strideY + p.x;
		source.vu += size_t(p.y / 2) * source.strideVu + p.x;
		source.width = p.width;
		source.height = p.height;
		const size_t size = encodeJpeg(scale(source, w, h, tiny), thumbnail,
					       entry<uint8_t>(settings, ANDROID_JPEG_THUMBNAIL_QUALITY, 85), {});
		if (size) {
			thumbnail.resize(size);
			exif.setThumbnail(std::move(thumbnail), Exif::JPEG);
		}
	}
	if (exif.generate())
		ALOGW("a photo without notes");

	if (b.width() <= sizeof(Trailer) || !waitFence(out.fence.get()) || !b.begin())
		return false;
	out.fence.set(-1);
	const size_t size = encodeJpeg(picture, { b.data(), b.width() - sizeof(Trailer) },
				       entry<uint8_t>(settings, ANDROID_JPEG_QUALITY, 95), exif.data());
	const Trailer trailer = { 0xff, int32_t(size) };
	if (size)
		memcpy(b.data() + b.width() - sizeof(trailer), &trailer, sizeof(trailer));
	b.end();
	return size;
}

/* -------- settings and results -------- */

void Session::toControls(const ::CameraMetadata &s, libcamera::ControlList &out)
{
	const libcamera::ControlInfoMap &has = camera_->controls();
	camera_metadata_ro_entry_t e;

	if (has.count(&controls::FrameDurationLimits)) {
		int64_t limits[2] = { 33333, 33333 };
		if (s.getEntry(ANDROID_CONTROL_AE_TARGET_FPS_RANGE, &e) && e.count == 2 && e.data.i32[0] > 0 &&
		    e.data.i32[1] >= e.data.i32[0]) {
			limits[0] = std::max<int64_t>(33333, 1000000 / e.data.i32[1]);
			limits[1] = std::max<int64_t>(limits[0], 1000000 / e.data.i32[0]);
		}
		out.set(controls::FrameDurationLimits, std::span<const int64_t, 2>(limits));
	}

	if (info_.canZoom) {
		Rectangle crop(info_.active.x, info_.active.y, info_.active.size());
		if (s.getEntry(ANDROID_SCALER_CROP_REGION, &e) && e.count == 4 && e.data.i32[2] > 0 && e.data.i32[3] > 0)
			crop = Rectangle(info_.active.x + e.data.i32[0], info_.active.y + e.data.i32[1],
					 e.data.i32[2], e.data.i32[3]).boundedTo(info_.active);
		out.set(controls::ScalerCrop, crop);
	}

	if (has.count(&controls::AeEnable))
		out.set(controls::AeEnable, entry<uint8_t>(s, ANDROID_CONTROL_AE_LOCK, 0) != ANDROID_CONTROL_AE_LOCK_ON);
	if (info_.hasEv)
		out.set(controls::ExposureValue, std::clamp(entry<int32_t>(s, ANDROID_CONTROL_AE_EXPOSURE_COMPENSATION, 0), -6, 6) / 3.0f);

	if (has.count(&controls::AeFlickerMode) && has.count(&controls::AeFlickerPeriod)) {
		int32_t period = 0;
		switch (entry<uint8_t>(s, ANDROID_CONTROL_AE_ANTIBANDING_MODE, ANDROID_CONTROL_AE_ANTIBANDING_MODE_AUTO)) {
		case ANDROID_CONTROL_AE_ANTIBANDING_MODE_50HZ: period = 10000; break;
		case ANDROID_CONTROL_AE_ANTIBANDING_MODE_60HZ: period = 8333; break;
		case ANDROID_CONTROL_AE_ANTIBANDING_MODE_AUTO: period = mainsIs60() ? 8333 : 10000; break;
		}
		out.set(controls::AeFlickerMode, period ? controls::AeFlickerModeManual : controls::AeFlickerModeOff);
		if (period)
			out.set(controls::AeFlickerPeriod, period);
	}

	if (!info_.hasAf)
		return;
	const uint8_t trigger = entry<uint8_t>(s, ANDROID_CONTROL_AF_TRIGGER, ANDROID_CONTROL_AF_TRIGGER_IDLE);
	const uint8_t mode = entry<uint8_t>(s, ANDROID_CONTROL_AF_MODE, ANDROID_CONTROL_AF_MODE_OFF);
	switch (mode) {
	case ANDROID_CONTROL_AF_MODE_OFF:
		out.set(controls::AfMode, controls::AfModeManual);
		break;
	case ANDROID_CONTROL_AF_MODE_AUTO:
	case ANDROID_CONTROL_AF_MODE_MACRO:
		out.set(controls::AfMode, controls::AfModeAuto);
		if (trigger == ANDROID_CONTROL_AF_TRIGGER_START)
			out.set(controls::AfTrigger, controls::AfTriggerStart);
		else if (trigger == ANDROID_CONTROL_AF_TRIGGER_CANCEL)
			out.set(controls::AfTrigger, controls::AfTriggerCancel);
		break;
	default:
		out.set(controls::AfMode, controls::AfModeContinuous);
		if (!has.count(&controls::AfPause))
			break;
		if (trigger == ANDROID_CONTROL_AF_TRIGGER_START)
			out.set(controls::AfPause, mode == ANDROID_CONTROL_AF_MODE_CONTINUOUS_VIDEO ?
						   controls::AfPauseImmediate : controls::AfPauseDeferred);
		else if (trigger == ANDROID_CONTROL_AF_TRIGGER_CANCEL)
			out.set(controls::AfPause, controls::AfPauseResume);
		break;
	}
}

/* The camera does not say when the exposure has settled, but one can see it */
uint8_t Session::aeState(const ::CameraMetadata &s, const libcamera::ControlList &got)
{
	const auto time = got.get(controls::ExposureTime);
	const uint8_t trigger = entry<uint8_t>(s, ANDROID_CONTROL_AE_PRECAPTURE_TRIGGER, ANDROID_CONTROL_AE_PRECAPTURE_TRIGGER_IDLE);

	if (time) {
		const double now = double(*time) * got.get(controls::AnalogueGain).value_or(1.0f) *
				   got.get(controls::DigitalGain).value_or(1.0f);
		const bool steady = exposure_ > 0 && std::abs(now / exposure_ - 1.0) < 0.08;

		exposure_ = exposure_ > 0 ? exposure_ * 0.6 + now * 0.4 : now;
		settled_ = steady ? settled_ + 1 : 0;
		unsettled_ = steady ? 0 : unsettled_ + 1;
		/* A lamp that flickers must not keep an app waiting for ever */
		if (settled_ >= 2 || unsettled_ >= 30)
			searching_ = false;
		else if (unsettled_ == 3)
			searching_ = true;
	}

	if (entry<uint8_t>(s, ANDROID_CONTROL_AE_LOCK, ANDROID_CONTROL_AE_LOCK_OFF) == ANDROID_CONTROL_AE_LOCK_ON) {
		precapture_ = 0;
		return ANDROID_CONTROL_AE_STATE_LOCKED;
	}
	if (trigger == ANDROID_CONTROL_AE_PRECAPTURE_TRIGGER_CANCEL) {
		precapture_ = 0;
		return ANDROID_CONTROL_AE_STATE_INACTIVE;
	}
	/* Before a photo: some apps wait to see this start and end */
	if (trigger == ANDROID_CONTROL_AE_PRECAPTURE_TRIGGER_START)
		precapture_ = 1;
	if (precapture_ && ++precapture_ <= 15 && (precapture_ < 4 || searching_))
		return ANDROID_CONTROL_AE_STATE_PRECAPTURE;
	precapture_ = 0;
	return searching_ ? ANDROID_CONTROL_AE_STATE_SEARCHING : ANDROID_CONTROL_AE_STATE_CONVERGED;
}

uint8_t Session::afState(const ::CameraMetadata &s, const libcamera::ControlList &got, uint8_t *lens)
{
	const uint8_t mode = entry<uint8_t>(s, ANDROID_CONTROL_AF_MODE, ANDROID_CONTROL_AF_MODE_OFF);
	const uint8_t trigger = entry<uint8_t>(s, ANDROID_CONTROL_AF_TRIGGER, ANDROID_CONTROL_AF_TRIGGER_IDLE);

	if (!info_.hasAf || mode == ANDROID_CONTROL_AF_MODE_OFF) {
		afMode_ = mode;
		return afState_ = ANDROID_CONTROL_AF_STATE_INACTIVE;
	}
	if (mode != afMode_) {
		afMode_ = mode;
		afTriggered_ = false;
		afState_ = ANDROID_CONTROL_AF_STATE_INACTIVE;
	}
	if (trigger == ANDROID_CONTROL_AF_TRIGGER_START)
		afTriggered_ = true;
	else if (trigger == ANDROID_CONTROL_AF_TRIGGER_CANCEL)
		afTriggered_ = false;

	const bool once = mode == ANDROID_CONTROL_AF_MODE_AUTO || mode == ANDROID_CONTROL_AF_MODE_MACRO;
	if (once && !afTriggered_)
		return afState_ = ANDROID_CONTROL_AF_STATE_INACTIVE;

	/* Not every picture comes with a state, then the last one still holds */
	const auto state = got.get(controls::AfState);
	if (!state)
		return afState_;
	const bool paused = !once && got.get(controls::AfPauseState).value_or(controls::AfPauseStateRunning) ==
					     controls::AfPauseStatePaused;
	switch (*state) {
	case controls::AfStateScanning:
		/* It was stopped on the way */
		if (paused && afTriggered_)
			return afState_ = ANDROID_CONTROL_AF_STATE_NOT_FOCUSED_LOCKED;
		*lens = ANDROID_LENS_STATE_MOVING;
		return afState_ = afTriggered_ ? ANDROID_CONTROL_AF_STATE_ACTIVE_SCAN : ANDROID_CONTROL_AF_STATE_PASSIVE_SCAN;
	case controls::AfStateFocused:
		return afState_ = afTriggered_ ? ANDROID_CONTROL_AF_STATE_FOCUSED_LOCKED : ANDROID_CONTROL_AF_STATE_PASSIVE_FOCUSED;
	case controls::AfStateFailed:
		return afState_ = afTriggered_ ? ANDROID_CONTROL_AF_STATE_NOT_FOCUSED_LOCKED : ANDROID_CONTROL_AF_STATE_PASSIVE_UNFOCUSED;
	default:
		return afState_ = afTriggered_ ? ANDROID_CONTROL_AF_STATE_NOT_FOCUSED_LOCKED : ANDROID_CONTROL_AF_STATE_INACTIVE;
	}
}

void Session::resultMetadata(const Frame &frame, int64_t timestamp, ::CameraMetadata &out)
{
	const libcamera::ControlList &got = frame.request->metadata();
	const ::CameraMetadata &s = *frame.settings;

	/* What was asked for, and then what came of it */
	copyKnown(s.getMetadata(), out);

	const int32_t exposure = got.get(controls::ExposureTime).value_or(10000);
	const float gain = got.get(controls::AnalogueGain).value_or(1.0f) * got.get(controls::DigitalGain).value_or(1.0f);
	const int64_t duration = got.get(controls::FrameDuration).value_or(kFrameDuration / 1000) * 1000;
	out.setEntry(ANDROID_SENSOR_TIMESTAMP, timestamp);
	out.setEntry(ANDROID_SENSOR_EXPOSURE_TIME, int64_t(exposure) * 1000);
	out.setEntry(ANDROID_SENSOR_SENSITIVITY, int32_t(std::lround(gain * 100)));
	out.setEntry(ANDROID_SENSOR_FRAME_DURATION, duration);
	out.setEntry(ANDROID_SENSOR_ROLLING_SHUTTER_SKEW, kReadout);
	out.setEntry(ANDROID_REQUEST_PIPELINE_DEPTH, uint8_t(4));
	out.setEntry(ANDROID_STATISTICS_SCENE_FLICKER, uint8_t(ANDROID_STATISTICS_SCENE_FLICKER_NONE));
	out.setEntry(ANDROID_FLASH_STATE, uint8_t(ANDROID_FLASH_STATE_UNAVAILABLE));
	out.setEntry(ANDROID_LENS_APERTURE, info_.aperture);
	out.setEntry(ANDROID_LENS_FOCAL_LENGTH, info_.focalLength);

	out.setEntry(ANDROID_CONTROL_AE_STATE, aeState(s, got));
	out.setEntry(ANDROID_CONTROL_AWB_STATE, uint8_t(ANDROID_CONTROL_AWB_STATE_CONVERGED));

	if (info_.canZoom) {
		const Rectangle crop = got.get(controls::ScalerCrop).value_or(info_.active);
		const int32_t region[] = { crop.x - info_.active.x, crop.y - info_.active.y,
					   int32_t(crop.width), int32_t(crop.height) };
		if (out.hasEntry(ANDROID_SCALER_CROP_REGION))
			out.updateEntry(ANDROID_SCALER_CROP_REGION, region);
		else
			out.addEntry(ANDROID_SCALER_CROP_REGION, region);
	}

	uint8_t lens = ANDROID_LENS_STATE_STATIONARY;
	out.setEntry(ANDROID_CONTROL_AF_STATE, afState(s, got, &lens));
	out.setEntry(ANDROID_LENS_STATE, lens);
}

void Session::notifyShutter(int32_t frame, int64_t timestamp, int64_t exposure)
{
	std::vector<device::NotifyMsg> out(1);
	device::ShutterMsg s;

	s.frameNumber = frame;
	s.timestamp = timestamp;
	s.readoutTimestamp = timestamp + exposure;
	out[0].set<device::NotifyMsg::Tag::shutter>(s);
	callback_->notify(out);
}

void Session::notifyError(int32_t frame, int32_t stream, device::ErrorCode code)
{
	std::vector<device::NotifyMsg> out(1);
	device::ErrorMsg e;

	e.frameNumber = frame;
	e.errorStreamId = stream;
	e.errorCode = code;
	out[0].set<device::NotifyMsg::Tag::error>(e);
	callback_->notify(out);
}

void Session::send(int32_t frame, std::vector<Output *> outputs, const ::CameraMetadata *metadata)
{
	std::vector<device::CaptureResult> out(1);
	device::CaptureResult &r = out[0];

	r.frameNumber = frame;
	r.fmqResultSize = 0;
	r.inputBuffer.streamId = -1;	/* 0 would be a stream */
	r.inputBuffer.bufferId = 0;
	if (metadata)
		toAidl(*metadata, &r.result);
	r.partialResult = r.result.metadata.empty() ? 0 : 1;
	for (Output *o : outputs) {
		device::StreamBuffer b;

		b.streamId = o->stream;
		b.bufferId = o->bufferId;
		b.status = o->ok ? device::BufferStatus::OK : device::BufferStatus::ERROR;
		/* One that was not waited for goes back */
		if (o->fence.get() >= 0)
			b.releaseFence.fds.push_back(std::move(o->fence));
		r.outputBuffers.push_back(std::move(b));
	}
	if (r.outputBuffers.empty() && r.result.metadata.empty())
		return;

	std::lock_guard l(resultLock_);
	callback_->processCaptureResult(out);
}
