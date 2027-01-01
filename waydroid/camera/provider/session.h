// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <aidl/android/hardware/camera/device/BnCameraDeviceSession.h>

#include <atomic>
#include <condition_variable>
#include <deque>
#include <map>
#include <mutex>
#include <set>
#include <thread>

#include <libcamera/camera.h>
#include <libcamera/framebuffer_allocator.h>
#include <libcamera/request.h>

#include "gralloc.h"
#include "info.h"
#include "jpeg.h"

namespace device = aidl::android::hardware::camera::device;

/* libcamera, which only runs while a camera is open: some lenses are powered as long as it does */
class Library
{
public:
	/* Shared by all, nullptr if it cannot start */
	static std::shared_ptr<Library> get();
	~Library();
	libcamera::CameraManager &manager() { return manager_; }

private:
	libcamera::CameraManager manager_;
	bool started_ = false;
};

/*
 * An open camera. The hardware delivers one stream of pictures, and each stream
 * that Android wants is made from it: scaled, copied or compressed.
 */
class Session : public device::BnCameraDeviceSession
{
public:
	Session(const CameraInfo &info, std::shared_ptr<Library> library, std::shared_ptr<libcamera::Camera> camera,
		std::shared_ptr<device::ICameraDeviceCallback> callback);
	~Session() override;

	bool isClosed() const { return closed_; }

	ndk::ScopedAStatus close() override;
	ndk::ScopedAStatus configureStreams(const device::StreamConfiguration &in, std::vector<device::HalStream> *out) override;
	ndk::ScopedAStatus constructDefaultRequestSettings(device::RequestTemplate type, device::CameraMetadata *out) override;
	ndk::ScopedAStatus flush() override;
	ndk::ScopedAStatus getCaptureRequestMetadataQueue(
		aidl::android::hardware::common::fmq::MQDescriptor<int8_t, aidl::android::hardware::common::fmq::SynchronizedReadWrite> *) override;
	ndk::ScopedAStatus getCaptureResultMetadataQueue(
		aidl::android::hardware::common::fmq::MQDescriptor<int8_t, aidl::android::hardware::common::fmq::SynchronizedReadWrite> *) override;
	ndk::ScopedAStatus isReconfigurationRequired(const device::CameraMetadata &, const device::CameraMetadata &, bool *out) override;
	ndk::ScopedAStatus processCaptureRequest(const std::vector<device::CaptureRequest> &requests,
						 const std::vector<device::BufferCache> &remove, int32_t *done) override;
	ndk::ScopedAStatus signalStreamFlush(const std::vector<int32_t> &, int32_t) override;
	ndk::ScopedAStatus repeatingRequestEnd(int32_t, const std::vector<int32_t> &) override;
	ndk::ScopedAStatus switchToOffline(const std::vector<int32_t> &, device::CameraOfflineSessionInfo *,
					   std::shared_ptr<device::ICameraOfflineSession> *) override;

private:
	struct Stream {
		libcamera::Size size;
		bool jpeg;
	};

	struct Output {
		int32_t stream;
		int64_t bufferId;
		libcamera::Size size;
		bool jpeg;
		std::shared_ptr<GraphicBuffer> buffer;
		ndk::ScopedFileDescriptor fence;	/* to wait for before writing */
		bool ok = false;
	};

	struct Frame {
		int32_t number;
		std::shared_ptr<const ::CameraMetadata> settings;
		std::unique_ptr<libcamera::Request> request;
		size_t picture;		/* index in pictures_ */
		std::vector<Output> outputs;
		bool failed = false;	/* the camera did not take it */
	};

	/* A buffer of the camera */
	struct Picture {
		libcamera::FrameBuffer *buffer = nullptr;
		uint8_t *base = nullptr;
		size_t length = 0;
		Nv21 view = {};
		bool free = true;
	};

	ndk::ScopedAStatus processOne(const device::CaptureRequest &request);
	bool stopCamera();
	void releasePictures();
	bool mapPictures();
	bool allocateOwn();
	void onComplete(libcamera::Request *request);

	void captureLoop();
	void jpegLoop();
	void finishFrame(std::unique_ptr<Frame> frame);
	bool writeYuv(const Nv21 &in, Output &out);
	void endRead(const Picture &picture);
	bool writeJpeg(const Nv21 &in, Output &out, const Frame &frame);
	void release(std::unique_ptr<Frame> frame);

	void toControls(const ::CameraMetadata &settings, libcamera::ControlList &controls);
	void resultMetadata(const Frame &frame, int64_t timestamp, ::CameraMetadata &out);
	uint8_t aeState(const ::CameraMetadata &settings, const libcamera::ControlList &got);
	uint8_t afState(const ::CameraMetadata &settings, const libcamera::ControlList &got, uint8_t *lens);
	void notifyShutter(int32_t frame, int64_t timestamp, int64_t exposure);
	void notifyError(int32_t frame, int32_t stream, device::ErrorCode code);
	void send(int32_t frame, std::vector<Output *> outputs, const ::CameraMetadata *metadata);

	const CameraInfo &info_;
	std::shared_ptr<Library> library_;
	std::shared_ptr<libcamera::Camera> camera_;
	const std::shared_ptr<device::ICameraDeviceCallback> callback_;

	std::mutex callLock_;		/* one call of Android at a time, but flush() */
	std::atomic<bool> closed_ = false;
	bool configured_ = false;
	std::map<int32_t, Stream> streams_;
	std::map<std::pair<int32_t, int64_t>, std::shared_ptr<GraphicBuffer>> buffers_;
	std::shared_ptr<const ::CameraMetadata> settings_;
	std::unique_ptr<libcamera::CameraConfiguration> config_;
	std::unique_ptr<libcamera::FrameBufferAllocator> allocator_;
	std::vector<std::unique_ptr<libcamera::FrameBuffer>> ownBuffers_;

	std::atomic<int> flushing_ = 0;
	std::mutex cameraLock_;		/* start, stop and the queue of the camera */
	bool running_ = false;

	std::mutex workLock_;		/* all below */
	std::condition_variable work_, done_;
	std::vector<Picture> pictures_;
	std::map<libcamera::Request *, std::unique_ptr<Frame>> captures_;	/* in the camera */
	std::deque<std::unique_ptr<Frame>> captured_, photos_;
	unsigned int pending_ = 0;	/* frames that Android waits for */
	bool quit_ = false, quitPhotos_ = false;

	std::mutex resultLock_;		/* Android takes one result at a time */

	/* Only used in the capture thread */
	std::vector<uint8_t> scratch_;
	std::vector<uint8_t> planes_;
	double exposure_ = 0;		/* the slow average of the last ones */
	unsigned int unsettled_ = 0, settled_ = 0, precapture_ = 0;
	bool searching_ = true;
	bool afTriggered_ = false;
	uint8_t afMode_ = 0, afState_ = 0;
	int64_t lastTimestamp_ = 0;

	std::thread captureThread_, jpegThread_;
};

/* Copies the entries that this code knows. Android has newer ones. */
void copyKnown(const camera_metadata_t *in, ::CameraMetadata &out);
void toAidl(const ::CameraMetadata &in, device::CameraMetadata *out);
