// SPDX-License-Identifier: Apache-2.0
#include "info.h"
#include "log.h"

#include <algorithm>
#include <cmath>
#include <libcamera/control_ids.h>
#include <libcamera/formats.h>
#include <libcamera/property_ids.h>
#include <system/graphics.h>

using libcamera::Rectangle;
using libcamera::Size;

namespace controls = libcamera::controls;
namespace properties = libcamera::properties;

namespace {

/* From the data sheets and what the makers publish. They only end up in the notes of a photo. */
struct Optics {
	const char *model;
	float pixel;		/* um, in the array that the driver reports */
	float focalLength;	/* mm */
	float aperture;
	float nearest;		/* 1/m, how close it can focus, only roughly */
};

constexpr Optics kOptics[] = {
	{ "s5kgnk", 2.4f, 6.9f, 1.68f, 6.7f },
	{ "imx386", 1.25f, 2.23f, 2.2f, 33.0f },
	{ "s5k3j1", 1.22f, 2.74f, 2.2f, 5.0f },
	{ "", 1.0f, 4.0f, 2.0f, 10.0f },
};

const Optics &optics(const std::string &model)
{
	for (const Optics &o : kOptics)
		if (!*o.model || model.find(o.model) != std::string::npos)
			return o;
	return std::end(kOptics)[-1];
}

/* Sizes that apps ask for. A camera offers those that it can fill. */
constexpr Size kSizes[] = {
	{ 176, 144 }, { 320, 240 }, { 352, 288 }, { 640, 360 }, { 640, 480 }, { 720, 480 },
	{ 800, 600 }, { 1024, 768 }, { 1280, 720 }, { 1280, 960 }, { 1440, 1080 },
	{ 1600, 1200 }, { 1920, 1080 }, { 1920, 1440 }, { 2560, 1440 }, { 2592, 1944 },
	{ 3264, 2448 }, { 3840, 2160 }, { 3840, 2736 }, { 4000, 3000 },
};

std::unique_ptr<libcamera::CameraConfiguration> configFor(libcamera::Camera &camera, const Size &size)
{
	auto config = camera.generateConfiguration({ libcamera::StreamRole::Viewfinder });
	if (!config || config->empty())
		return nullptr;
	config->at(0).pixelFormat = libcamera::formats::NV21;
	config->at(0).size = size;
	if (config->validate() == libcamera::CameraConfiguration::Invalid ||
	    config->at(0).size != size || config->at(0).pixelFormat != libcamera::formats::NV21)
		return nullptr;
	return config;
}

constexpr int kFormats[] = {
	HAL_PIXEL_FORMAT_IMPLEMENTATION_DEFINED, HAL_PIXEL_FORMAT_YCBCR_420_888, HAL_PIXEL_FORMAT_BLOB,
};

/* Time that a photo takes after the shutter, when no other may start */
int64_t stall(const Size &s)
{
	return 20000000 + int64_t(s.width) * s.height * 12;
}

void fillCharacteristics(CameraInfo &info, const libcamera::Camera &camera, const Optics &lens)
{
	const libcamera::ControlInfoMap &controls = camera.controls();
	::CameraMetadata &m = info.characteristics;
	std::vector<int32_t> keys;
	auto add = [&](uint32_t tag, const auto &value) {
		m.addEntry(tag, value);
		keys.push_back(tag);
	};
	using Bytes = std::vector<uint8_t>;
	using Ints = std::vector<int32_t>;
	using Longs = std::vector<int64_t>;
	using Floats = std::vector<float>;

	const Size array(info.active.width, info.active.height);

	add(ANDROID_COLOR_CORRECTION_AVAILABLE_ABERRATION_MODES, Bytes{ ANDROID_COLOR_CORRECTION_ABERRATION_MODE_OFF });

	add(ANDROID_CONTROL_AE_AVAILABLE_ANTIBANDING_MODES,
	    Bytes{ ANDROID_CONTROL_AE_ANTIBANDING_MODE_OFF, ANDROID_CONTROL_AE_ANTIBANDING_MODE_50HZ,
		   ANDROID_CONTROL_AE_ANTIBANDING_MODE_60HZ, ANDROID_CONTROL_AE_ANTIBANDING_MODE_AUTO });
	add(ANDROID_CONTROL_AE_AVAILABLE_MODES, Bytes{ ANDROID_CONTROL_AE_MODE_ON });
	add(ANDROID_CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES, Ints{ 15, 30, 30, 30 });
	add(ANDROID_CONTROL_AE_COMPENSATION_RANGE, info.hasEv ? Ints{ -6, 6 } : Ints{ 0, 0 });
	const camera_metadata_rational_t step[] = { { info.hasEv ? 1 : 0, info.hasEv ? 3 : 1 } };
	add(ANDROID_CONTROL_AE_COMPENSATION_STEP, step);
	add(ANDROID_CONTROL_AE_LOCK_AVAILABLE,
	    Bytes{ controls.count(&controls::AeEnable) ? uint8_t(ANDROID_CONTROL_AE_LOCK_AVAILABLE_TRUE) :
							 uint8_t(ANDROID_CONTROL_AE_LOCK_AVAILABLE_FALSE) });
	add(ANDROID_CONTROL_AF_AVAILABLE_MODES,
	    info.hasAf ? Bytes{ ANDROID_CONTROL_AF_MODE_OFF, ANDROID_CONTROL_AF_MODE_AUTO, ANDROID_CONTROL_AF_MODE_MACRO,
				ANDROID_CONTROL_AF_MODE_CONTINUOUS_VIDEO, ANDROID_CONTROL_AF_MODE_CONTINUOUS_PICTURE } :
			 Bytes{ ANDROID_CONTROL_AF_MODE_OFF });
	add(ANDROID_CONTROL_AVAILABLE_EFFECTS, Bytes{ ANDROID_CONTROL_EFFECT_MODE_OFF });
	add(ANDROID_CONTROL_AVAILABLE_MODES, Bytes{ ANDROID_CONTROL_MODE_OFF, ANDROID_CONTROL_MODE_AUTO });
	add(ANDROID_CONTROL_AVAILABLE_SCENE_MODES, Bytes{ ANDROID_CONTROL_SCENE_MODE_DISABLED });
	add(ANDROID_CONTROL_AVAILABLE_VIDEO_STABILIZATION_MODES, Bytes{ ANDROID_CONTROL_VIDEO_STABILIZATION_MODE_OFF });
	add(ANDROID_CONTROL_AWB_AVAILABLE_MODES, Bytes{ ANDROID_CONTROL_AWB_MODE_AUTO });
	add(ANDROID_CONTROL_AWB_LOCK_AVAILABLE, Bytes{ ANDROID_CONTROL_AWB_LOCK_AVAILABLE_FALSE });
	add(ANDROID_CONTROL_MAX_REGIONS, Ints{ 0, 0, 0 });

	add(ANDROID_EDGE_AVAILABLE_EDGE_MODES, Bytes{ ANDROID_EDGE_MODE_OFF, ANDROID_EDGE_MODE_FAST });
	add(ANDROID_FLASH_INFO_AVAILABLE, Bytes{ ANDROID_FLASH_INFO_AVAILABLE_FALSE });
	add(ANDROID_HOT_PIXEL_AVAILABLE_HOT_PIXEL_MODES, Bytes{ ANDROID_HOT_PIXEL_MODE_OFF, ANDROID_HOT_PIXEL_MODE_FAST });
	add(ANDROID_INFO_SUPPORTED_HARDWARE_LEVEL, Bytes{ ANDROID_INFO_SUPPORTED_HARDWARE_LEVEL_LIMITED });

	const Size &largest = info.sizes.back();
	add(ANDROID_JPEG_AVAILABLE_THUMBNAIL_SIZES, Ints{ 0, 0, 160, 120, 176, 144, 240, 160, 256, 144, 320, 240 });
	add(ANDROID_JPEG_MAX_SIZE, Ints{ int32_t(largest.width * largest.height * 3 / 2) });

	add(ANDROID_LENS_FACING, Bytes{ uint8_t(info.facing) });
	add(ANDROID_LENS_INFO_AVAILABLE_APERTURES, Floats{ lens.aperture });
	add(ANDROID_LENS_INFO_AVAILABLE_FILTER_DENSITIES, Floats{ 0 });
	add(ANDROID_LENS_INFO_AVAILABLE_FOCAL_LENGTHS, Floats{ lens.focalLength });
	add(ANDROID_LENS_INFO_AVAILABLE_OPTICAL_STABILIZATION, Bytes{ ANDROID_LENS_OPTICAL_STABILIZATION_MODE_OFF });
	add(ANDROID_LENS_INFO_FOCUS_DISTANCE_CALIBRATION, Bytes{ ANDROID_LENS_INFO_FOCUS_DISTANCE_CALIBRATION_UNCALIBRATED });
	add(ANDROID_LENS_INFO_HYPERFOCAL_DISTANCE, Floats{ info.hasAf ? 0.2f : 0.0f });
	/* 0 would mean that the lens cannot move */
	add(ANDROID_LENS_INFO_MINIMUM_FOCUS_DISTANCE, Floats{ info.hasAf ? lens.nearest : 0.0f });

	add(ANDROID_NOISE_REDUCTION_AVAILABLE_NOISE_REDUCTION_MODES,
	    Bytes{ ANDROID_NOISE_REDUCTION_MODE_OFF, ANDROID_NOISE_REDUCTION_MODE_FAST });

	add(ANDROID_REQUEST_AVAILABLE_CAPABILITIES, Bytes{ ANDROID_REQUEST_AVAILABLE_CAPABILITIES_BACKWARD_COMPATIBLE });
	add(ANDROID_REQUEST_AVAILABLE_SESSION_KEYS, Ints{ ANDROID_CONTROL_AE_TARGET_FPS_RANGE });
	add(ANDROID_REQUEST_MAX_NUM_INPUT_STREAMS, Ints{ 0 });
	add(ANDROID_REQUEST_MAX_NUM_OUTPUT_STREAMS, Ints{ 0, 3, 1 });
	add(ANDROID_REQUEST_PARTIAL_RESULT_COUNT, Ints{ 1 });
	add(ANDROID_REQUEST_PIPELINE_MAX_DEPTH, Bytes{ 8 });

	float zoom = 1.0f;
	if (info.canZoom) {
		const libcamera::ControlInfo &crop = controls.at(&controls::ScalerCrop);
		const Rectangle min = crop.min().get<Rectangle>(), max = crop.max().get<Rectangle>();
		if (min.width && min.height)
			zoom = std::clamp(std::min(1.0f * max.width / min.width, 1.0f * max.height / min.height), 1.0f, 8.0f);
	}
	add(ANDROID_SCALER_AVAILABLE_MAX_DIGITAL_ZOOM, Floats{ zoom });
	add(ANDROID_SCALER_CROPPING_TYPE, Bytes{ ANDROID_SCALER_CROPPING_TYPE_CENTER_ONLY });

	Ints configs;
	Longs durations, stalls;
	for (int format : kFormats) {
		/* Largest first, as many apps take the first one for the best */
		for (auto it = info.sizes.rbegin(); it != info.sizes.rend(); ++it) {
			const Size &s = *it;
			const bool blob = format == HAL_PIXEL_FORMAT_BLOB;
			configs.insert(configs.end(), { format, int32_t(s.width), int32_t(s.height),
							ANDROID_SCALER_AVAILABLE_STREAM_CONFIGURATIONS_OUTPUT });
			durations.insert(durations.end(), { format, int64_t(s.width), int64_t(s.height), kFrameDuration });
			stalls.insert(stalls.end(), { format, int64_t(s.width), int64_t(s.height), blob ? stall(s) : 0 });
		}
	}
	add(ANDROID_SCALER_AVAILABLE_STREAM_CONFIGURATIONS, configs);
	add(ANDROID_SCALER_AVAILABLE_MIN_FRAME_DURATIONS, durations);
	add(ANDROID_SCALER_AVAILABLE_STALL_DURATIONS, stalls);

	add(ANDROID_SENSOR_AVAILABLE_TEST_PATTERN_MODES, Ints{ ANDROID_SENSOR_TEST_PATTERN_MODE_OFF });
	/* Android counts from the corner of the active area */
	add(ANDROID_SENSOR_INFO_ACTIVE_ARRAY_SIZE, Ints{ 0, 0, int32_t(array.width), int32_t(array.height) });
	add(ANDROID_SENSOR_INFO_PRE_CORRECTION_ACTIVE_ARRAY_SIZE, Ints{ 0, 0, int32_t(array.width), int32_t(array.height) });
	add(ANDROID_SENSOR_INFO_PIXEL_ARRAY_SIZE, Ints{ int32_t(array.width), int32_t(array.height) });

	const Rectangle whole = camera.properties().get(properties::PixelArrayArea).value_or(info.active);
	const float width = lens.pixel * whole.width / 1000, height = lens.pixel * whole.height / 1000;
	add(ANDROID_SENSOR_INFO_PHYSICAL_SIZE, Floats{ width, height });

	auto exposure = controls.find(&controls::ExposureTime);
	if (exposure != controls.end())
		add(ANDROID_SENSOR_INFO_EXPOSURE_TIME_RANGE,
		    Longs{ exposure->second.min().get<int32_t>() * 1000LL, exposure->second.max().get<int32_t>() * 1000LL });
	auto gain = controls.find(&controls::AnalogueGain);
	const float maxGain = gain != controls.end() ? gain->second.max().get<float>() : 16.0f;
	add(ANDROID_SENSOR_INFO_SENSITIVITY_RANGE, Ints{ 100, int32_t(std::max(8.0f, maxGain) * 100) });
	add(ANDROID_SENSOR_INFO_MAX_FRAME_DURATION, Longs{ 200000000 });
	add(ANDROID_SENSOR_INFO_TIMESTAMP_SOURCE, Bytes{ ANDROID_SENSOR_INFO_TIMESTAMP_SOURCE_UNKNOWN });
	add(ANDROID_SENSOR_ORIENTATION, Ints{ info.orientation });

	add(ANDROID_SHADING_AVAILABLE_MODES, Bytes{ ANDROID_SHADING_MODE_OFF, ANDROID_SHADING_MODE_FAST });
	add(ANDROID_STATISTICS_INFO_AVAILABLE_FACE_DETECT_MODES, Bytes{ ANDROID_STATISTICS_FACE_DETECT_MODE_OFF });
	add(ANDROID_STATISTICS_INFO_AVAILABLE_HOT_PIXEL_MAP_MODES, Bytes{ ANDROID_STATISTICS_HOT_PIXEL_MAP_MODE_OFF });
	add(ANDROID_STATISTICS_INFO_AVAILABLE_LENS_SHADING_MAP_MODES, Bytes{ ANDROID_STATISTICS_LENS_SHADING_MAP_MODE_OFF });
	add(ANDROID_STATISTICS_INFO_MAX_FACE_COUNT, Ints{ 0 });
	add(ANDROID_SYNC_MAX_LATENCY, Ints{ ANDROID_SYNC_MAX_LATENCY_UNKNOWN });
	add(ANDROID_TONEMAP_AVAILABLE_TONE_MAP_MODES, Bytes{ ANDROID_TONEMAP_MODE_FAST });
	add(ANDROID_TONEMAP_MAX_CURVE_POINTS, Ints{ 64 });

	Ints request = {
		ANDROID_COLOR_CORRECTION_ABERRATION_MODE, ANDROID_CONTROL_AE_ANTIBANDING_MODE,
		ANDROID_CONTROL_AE_EXPOSURE_COMPENSATION, ANDROID_CONTROL_AE_LOCK, ANDROID_CONTROL_AE_MODE,
		ANDROID_CONTROL_AE_PRECAPTURE_TRIGGER, ANDROID_CONTROL_AE_TARGET_FPS_RANGE, ANDROID_CONTROL_AF_MODE,
		ANDROID_CONTROL_AF_TRIGGER, ANDROID_CONTROL_AWB_LOCK, ANDROID_CONTROL_AWB_MODE,
		ANDROID_CONTROL_CAPTURE_INTENT, ANDROID_CONTROL_EFFECT_MODE, ANDROID_CONTROL_MODE,
		ANDROID_CONTROL_SCENE_MODE, ANDROID_CONTROL_VIDEO_STABILIZATION_MODE, ANDROID_EDGE_MODE,
		ANDROID_FLASH_MODE, ANDROID_HOT_PIXEL_MODE, ANDROID_JPEG_GPS_COORDINATES, ANDROID_JPEG_GPS_PROCESSING_METHOD,
		ANDROID_JPEG_GPS_TIMESTAMP, ANDROID_JPEG_ORIENTATION, ANDROID_JPEG_QUALITY, ANDROID_JPEG_THUMBNAIL_QUALITY,
		ANDROID_JPEG_THUMBNAIL_SIZE, ANDROID_LENS_APERTURE, ANDROID_LENS_FILTER_DENSITY, ANDROID_LENS_FOCAL_LENGTH,
		ANDROID_LENS_OPTICAL_STABILIZATION_MODE, ANDROID_NOISE_REDUCTION_MODE, ANDROID_SCALER_CROP_REGION,
		ANDROID_SENSOR_TEST_PATTERN_MODE, ANDROID_SHADING_MODE, ANDROID_STATISTICS_FACE_DETECT_MODE,
		ANDROID_STATISTICS_HOT_PIXEL_MAP_MODE, ANDROID_STATISTICS_LENS_SHADING_MAP_MODE, ANDROID_TONEMAP_MODE,
	};
	Ints result = request;
	result.insert(result.end(), {
		ANDROID_CONTROL_AE_STATE, ANDROID_CONTROL_AF_STATE, ANDROID_CONTROL_AWB_STATE, ANDROID_FLASH_STATE,
		ANDROID_LENS_STATE, ANDROID_REQUEST_PIPELINE_DEPTH, ANDROID_SENSOR_EXPOSURE_TIME,
		ANDROID_SENSOR_FRAME_DURATION, ANDROID_SENSOR_ROLLING_SHUTTER_SKEW, ANDROID_SENSOR_SENSITIVITY,
		ANDROID_SENSOR_TIMESTAMP, ANDROID_STATISTICS_SCENE_FLICKER,
	});
	m.addEntry(ANDROID_REQUEST_AVAILABLE_REQUEST_KEYS, request);
	m.addEntry(ANDROID_REQUEST_AVAILABLE_RESULT_KEYS, result);
	m.addEntry(ANDROID_REQUEST_AVAILABLE_CHARACTERISTICS_KEYS, keys);
}

void fillTemplates(CameraInfo &info)
{
	constexpr std::pair<int, uint8_t> kinds[] = {
		{ 1, ANDROID_CONTROL_CAPTURE_INTENT_PREVIEW },
		{ 2, ANDROID_CONTROL_CAPTURE_INTENT_STILL_CAPTURE },
		{ 3, ANDROID_CONTROL_CAPTURE_INTENT_VIDEO_RECORD },
		{ 4, ANDROID_CONTROL_CAPTURE_INTENT_VIDEO_SNAPSHOT },
	};

	for (auto [kind, intent] : kinds) {
		const bool video = kind == 3 || kind == 4;
		::CameraMetadata m(64, 1024);
		auto byte = [&](uint32_t tag, uint8_t value) { m.addEntry(tag, value); };

		byte(ANDROID_COLOR_CORRECTION_ABERRATION_MODE, ANDROID_COLOR_CORRECTION_ABERRATION_MODE_OFF);
		byte(ANDROID_CONTROL_AE_ANTIBANDING_MODE, ANDROID_CONTROL_AE_ANTIBANDING_MODE_AUTO);
		m.addEntry(ANDROID_CONTROL_AE_EXPOSURE_COMPENSATION, int32_t(0));
		byte(ANDROID_CONTROL_AE_LOCK, ANDROID_CONTROL_AE_LOCK_OFF);
		byte(ANDROID_CONTROL_AE_MODE, ANDROID_CONTROL_AE_MODE_ON);
		byte(ANDROID_CONTROL_AE_PRECAPTURE_TRIGGER, ANDROID_CONTROL_AE_PRECAPTURE_TRIGGER_IDLE);
		m.addEntry(ANDROID_CONTROL_AE_TARGET_FPS_RANGE, std::vector<int32_t>{ video ? 30 : 15, 30 });
		byte(ANDROID_CONTROL_AF_MODE, !info.hasAf ? ANDROID_CONTROL_AF_MODE_OFF :
					      video ? ANDROID_CONTROL_AF_MODE_CONTINUOUS_VIDEO :
						      ANDROID_CONTROL_AF_MODE_CONTINUOUS_PICTURE);
		byte(ANDROID_CONTROL_AF_TRIGGER, ANDROID_CONTROL_AF_TRIGGER_IDLE);
		byte(ANDROID_CONTROL_AWB_LOCK, ANDROID_CONTROL_AWB_LOCK_OFF);
		byte(ANDROID_CONTROL_AWB_MODE, ANDROID_CONTROL_AWB_MODE_AUTO);
		byte(ANDROID_CONTROL_CAPTURE_INTENT, intent);
		byte(ANDROID_CONTROL_EFFECT_MODE, ANDROID_CONTROL_EFFECT_MODE_OFF);
		byte(ANDROID_CONTROL_MODE, ANDROID_CONTROL_MODE_AUTO);
		byte(ANDROID_CONTROL_SCENE_MODE, ANDROID_CONTROL_SCENE_MODE_DISABLED);
		byte(ANDROID_CONTROL_VIDEO_STABILIZATION_MODE, ANDROID_CONTROL_VIDEO_STABILIZATION_MODE_OFF);
		byte(ANDROID_EDGE_MODE, ANDROID_EDGE_MODE_FAST);
		byte(ANDROID_FLASH_MODE, ANDROID_FLASH_MODE_OFF);
		byte(ANDROID_HOT_PIXEL_MODE, ANDROID_HOT_PIXEL_MODE_FAST);
		m.addEntry(ANDROID_JPEG_ORIENTATION, int32_t(0));
		byte(ANDROID_JPEG_QUALITY, 95);
		byte(ANDROID_JPEG_THUMBNAIL_QUALITY, 85);
		m.addEntry(ANDROID_JPEG_THUMBNAIL_SIZE, std::vector<int32_t>{ 320, 240 });
		m.addEntry(ANDROID_LENS_APERTURE, info.aperture);
		m.addEntry(ANDROID_LENS_FILTER_DENSITY, 0.0f);
		m.addEntry(ANDROID_LENS_FOCAL_LENGTH, info.focalLength);
		byte(ANDROID_LENS_OPTICAL_STABILIZATION_MODE, ANDROID_LENS_OPTICAL_STABILIZATION_MODE_OFF);
		byte(ANDROID_NOISE_REDUCTION_MODE, ANDROID_NOISE_REDUCTION_MODE_FAST);
		/* Android's zoom only changes a region that is there */
		m.addEntry(ANDROID_SCALER_CROP_REGION,
			   std::vector<int32_t>{ 0, 0, int32_t(info.active.width), int32_t(info.active.height) });
		m.addEntry(ANDROID_SENSOR_TEST_PATTERN_MODE, int32_t(ANDROID_SENSOR_TEST_PATTERN_MODE_OFF));
		byte(ANDROID_SHADING_MODE, ANDROID_SHADING_MODE_FAST);
		byte(ANDROID_STATISTICS_FACE_DETECT_MODE, ANDROID_STATISTICS_FACE_DETECT_MODE_OFF);
		byte(ANDROID_STATISTICS_HOT_PIXEL_MAP_MODE, ANDROID_STATISTICS_HOT_PIXEL_MAP_MODE_OFF);
		byte(ANDROID_STATISTICS_LENS_SHADING_MAP_MODE, ANDROID_STATISTICS_LENS_SHADING_MAP_MODE_OFF);
		byte(ANDROID_TONEMAP_MODE, ANDROID_TONEMAP_MODE_FAST);
		info.templates.emplace(kind, m);
	}
}

std::unique_ptr<CameraInfo> readCamera(libcamera::Camera &camera)
{
	const libcamera::ControlList &props = camera.properties();
	const libcamera::ControlInfoMap &controls = camera.controls();
	auto info = std::make_unique<CameraInfo>();

	info->id = camera.id();
	switch (props.get(properties::Location).value_or(properties::LocationExternal)) {
	case properties::LocationFront: info->facing = ANDROID_LENS_FACING_FRONT; break;
	case properties::LocationBack: info->facing = ANDROID_LENS_FACING_BACK; break;
	default: info->facing = ANDROID_LENS_FACING_EXTERNAL; break;
	}
	/* libcamera counts the other way round */
	info->orientation = (360 - props.get(properties::Rotation).value_or(0) % 360) % 360;
	info->hasAf = controls.count(&controls::AfMode) && controls.count(&controls::AfTrigger);
	info->hasEv = controls.count(&controls::ExposureValue);
	info->canZoom = controls.count(&controls::ScalerCrop);

	if (camera.acquire()) {
		ALOGE("%s is in use, so it stays away", info->id.c_str());
		return nullptr;
	}
	for (const Size &s : kSizes)
		if (configFor(camera, s))
			info->sizes.push_back(s);
	camera.release();
	if (info->sizes.empty()) {
		ALOGE("%s offers no size", info->id.c_str());
		return nullptr;
	}

	/* What the sensor hands out as a whole. The zoom is counted in it. */
	if (info->canZoom)
		info->active = controls.at(&controls::ScalerCrop).max().get<Rectangle>();
	else if (auto areas = props.get(properties::PixelArrayActiveAreas); areas && !areas->empty())
		info->active = (*areas)[0];
	if (info->active.isNull())
		info->active = Rectangle(info->sizes.back());
	std::erase_if(info->sizes, [&](const Size &s) {
		return s.width > info->active.width || s.height > info->active.height;
	});
	if (info->sizes.empty())
		return nullptr;

	const Optics &lens = optics(std::string(props.get(properties::Model).value_or("")));
	info->aperture = lens.aperture;
	info->focalLength = lens.focalLength;
	fillCharacteristics(*info, camera, lens);
	fillTemplates(*info);
	if (!info->characteristics.isValid()) {
		ALOGE("%s: the description failed", info->id.c_str());
		return nullptr;
	}
	ALOGI("%s: facing %d, %d degrees, array %s, up to %s, focus %d, exposure value %d", info->id.c_str(),
	      info->facing, info->orientation, info->active.toString().c_str(),
	      info->sizes.back().toString().c_str(), info->hasAf, info->hasEv);
	return info;
}

} /* namespace */

Rectangle middle(const Size &in, const Size &shape)
{
	const Size s = in.boundedToAspectRatio(shape).alignedDownTo(2, 2);

	return { int((in.width - s.width) / 2) & ~1, int((in.height - s.height) / 2) & ~1, s };
}

bool CameraInfo::offers(const Size &size) const
{
	return std::find(sizes.begin(), sizes.end(), size) != sizes.end();
}

Size CameraInfo::captureSize(const std::vector<Size> &streams) const
{
	if (streams.empty())
		return {};
	const Size &first = streams.front();
	const bool same = std::all_of(streams.begin(), streams.end(), [&](const Size &s) {
		return uint64_t(s.width) * first.height == uint64_t(s.height) * first.width;
	});
	auto covers = [&](const Size &s) {
		return std::all_of(streams.begin(), streams.end(), [&](const Size &t) {
			const Rectangle part = middle(s, t);
			return part.width >= t.width && part.height >= t.height;
		});
	};

	/* One shape for all, or the whole picture, of which each stream takes its part */
	for (const Size &s : sizes) {
		const bool shape = same ? uint64_t(s.width) * first.height == uint64_t(s.height) * first.width :
					  s.width * 3 == s.height * 4;
		if (shape && covers(s))
			return s;
	}
	/* Not every sensor is 4:3 */
	for (const Size &s : sizes)
		if (covers(s))
			return s;
	return {};
}

std::vector<std::unique_ptr<CameraInfo>> readCameras(libcamera::CameraManager &manager)
{
	std::vector<std::unique_ptr<CameraInfo>> list;

	for (const auto &camera : manager.cameras())
		if (auto info = readCamera(*camera))
			list.push_back(std::move(info));

	/* By facing: the best of the back, the best of the front, then the others */
	auto area = [](const CameraInfo &i) { return uint64_t(i.active.width) * i.active.height; };
	std::stable_sort(list.begin(), list.end(), [&](const auto &a, const auto &b) { return area(*a) > area(*b); });
	std::vector<std::unique_ptr<CameraInfo>> sorted;
	for (int facing : { ANDROID_LENS_FACING_BACK, ANDROID_LENS_FACING_FRONT }) {
		auto it = std::find_if(list.begin(), list.end(), [&](const auto &i) { return i->facing == facing; });
		if (it != list.end()) {
			sorted.push_back(std::move(*it));
			list.erase(it);
		}
	}
	std::move(list.begin(), list.end(), std::back_inserter(sorted));
	return sorted;
}
