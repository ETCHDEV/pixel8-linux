// SPDX-License-Identifier: Apache-2.0
/*
 * Android's camera provider on top of libcamera, for Waydroid on phones that run
 * a mainline kernel. The cameras are those that libcamera knows on this device.
 */
#include <aidl/android/hardware/camera/device/BnCameraDevice.h>
#include <aidl/android/hardware/camera/provider/BnCameraProvider.h>
#include <android/binder_manager.h>
#include <android/binder_process.h>

#include <system/graphics.h>
#include <unistd.h>

#include "info.h"
#include "log.h"
#include "session.h"
#include "status.h"

using ndk::ScopedAStatus;
namespace common = aidl::android::hardware::camera::common;
namespace provider = aidl::android::hardware::camera::provider;

namespace {

/* The version is that of the interface */
const std::string kPrefix = "device@1.1/internal/";

class Device : public device::BnCameraDevice
{
public:
	Device(const CameraInfo &info) : info_(info) {}

	ScopedAStatus getCameraCharacteristics(device::CameraMetadata *out) override
	{
		toAidl(info_.characteristics, out);
		return ScopedAStatus::ok();
	}

	ScopedAStatus getPhysicalCameraCharacteristics(const std::string &, device::CameraMetadata *) override
	{
		return failed(Status::ILLEGAL_ARGUMENT);
	}

	ScopedAStatus getResourceCost(common::CameraResourceCost *out) override
	{
		out->resourceCost = 100;	/* they share the image processor */
		return ScopedAStatus::ok();
	}

	ScopedAStatus isStreamCombinationSupported(const device::StreamConfiguration &in, bool *out) override
	{
		std::vector<libcamera::Size> sizes;
		unsigned int photos = 0;

		*out = false;
		for (const device::Stream &s : in.streams) {
			const libcamera::Size size(s.width, s.height);

			if (s.streamType != device::StreamType::OUTPUT || !info_.offers(size))
				return ScopedAStatus::ok();
			photos += int(s.format) == HAL_PIXEL_FORMAT_BLOB;
			sizes.push_back(size);
		}
		*out = photos <= 1 && !info_.captureSize(sizes).isNull();
		return ScopedAStatus::ok();
	}

	ScopedAStatus open(const std::shared_ptr<device::ICameraDeviceCallback> &callback,
			   std::shared_ptr<device::ICameraDeviceSession> *out) override
	{
		std::lock_guard l(lock_);

		if (!callback)
			return failed(Status::ILLEGAL_ARGUMENT);
		if (auto old = session_.lock(); old && !old->isClosed())
			return failed(Status::CAMERA_IN_USE);

		auto library = Library::get();
		auto camera = library ? library->manager().get(info_.id) : nullptr;
		if (!camera) {
			ALOGE("%s is gone", info_.id.c_str());
			return failed(Status::CAMERA_DISCONNECTED);
		}
		/* An app that was just killed can still be on its way out */
		int ret = camera->acquire();
		for (int i = 0; ret == -EBUSY && i < 60; i++) {
			usleep(50000);
			ret = camera->acquire();
		}
		if (ret) {
			ALOGE("%s is in use outside of Android: %d", info_.id.c_str(), ret);
			return failed(Status::CAMERA_IN_USE);
		}
		auto session = ndk::SharedRefBase::make<Session>(info_, library, camera, callback);
		session_ = session;
		*out = session;
		return ScopedAStatus::ok();
	}

	ScopedAStatus openInjectionSession(const std::shared_ptr<device::ICameraDeviceCallback> &,
					   std::shared_ptr<device::ICameraInjectionSession> *) override
	{
		return failed(Status::OPERATION_NOT_SUPPORTED);
	}
	ScopedAStatus setTorchMode(bool) override { return failed(Status::OPERATION_NOT_SUPPORTED); }
	ScopedAStatus turnOnTorchWithStrengthLevel(int32_t) override { return failed(Status::OPERATION_NOT_SUPPORTED); }
	ScopedAStatus getTorchStrengthLevel(int32_t *) override { return failed(Status::OPERATION_NOT_SUPPORTED); }

private:
	const CameraInfo &info_;
	std::mutex lock_;
	std::weak_ptr<Session> session_;
};

class Provider : public provider::BnCameraProvider
{
public:
	Provider(std::vector<std::unique_ptr<CameraInfo>> cameras) : cameras_(std::move(cameras))
	{
		for (const auto &c : cameras_)
			devices_.push_back(ndk::SharedRefBase::make<Device>(*c));
	}

	ScopedAStatus setCallback(const std::shared_ptr<provider::ICameraProviderCallback> &callback) override
	{
		return callback ? ScopedAStatus::ok() : failed(Status::ILLEGAL_ARGUMENT);
	}

	ScopedAStatus getVendorTags(std::vector<common::VendorTagSection> *) override { return ScopedAStatus::ok(); }

	ScopedAStatus getCameraIdList(std::vector<std::string> *out) override
	{
		for (size_t i = 0; i < devices_.size(); i++)
			out->push_back(kPrefix + std::to_string(i));
		return ScopedAStatus::ok();
	}

	ScopedAStatus getCameraDeviceInterface(const std::string &name, std::shared_ptr<device::ICameraDevice> *out) override
	{
		for (size_t i = 0; i < devices_.size(); i++) {
			if (name == kPrefix + std::to_string(i)) {
				*out = devices_[i];
				return ScopedAStatus::ok();
			}
		}
		return failed(Status::ILLEGAL_ARGUMENT);
	}

	ScopedAStatus notifyDeviceStateChange(int64_t) override { return ScopedAStatus::ok(); }

	/* One at a time */
	ScopedAStatus getConcurrentCameraIds(std::vector<provider::ConcurrentCameraIdCombination> *) override
	{
		return ScopedAStatus::ok();
	}
	ScopedAStatus isConcurrentStreamCombinationSupported(const std::vector<provider::CameraIdAndStreamCombination> &,
							     bool *) override
	{
		return failed(Status::OPERATION_NOT_SUPPORTED);
	}

private:
	const std::vector<std::unique_ptr<CameraInfo>> cameras_;
	std::vector<std::shared_ptr<Device>> devices_;
};

} /* namespace */

int main()
{
	std::vector<std::unique_ptr<CameraInfo>> cameras;

	if (auto library = Library::get())
		cameras = readCameras(library->manager());
	if (cameras.empty()) {
		/* Perhaps another program has them. Android starts this again. */
		ALOGE("no camera, another try in half a minute");
		sleep(30);
		return 1;
	}

	ABinderProcess_setThreadPoolMaxThreadCount(6);
	ABinderProcess_startThreadPool();
	auto service = ndk::SharedRefBase::make<Provider>(std::move(cameras));
	const std::string name = std::string(Provider::descriptor) + "/internal/0";
	if (int ret = AServiceManager_addService(service->asBinder().get(), name.c_str())) {
		ALOGE("Android does not take the service: %d", ret);
		return 1;
	}
	ALOGI("ready");
	ABinderProcess_joinThreadPool();
	return 1;
}
