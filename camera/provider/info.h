// SPDX-License-Identifier: Apache-2.0
/* What Android wants to know about a camera before it opens it */
#pragma once

#include <libcamera/camera.h>
#include <libcamera/camera_manager.h>
#include <libcamera/geometry.h>

#include <map>
#include <memory>
#include <string>
#include <vector>

#include "camera_metadata.h"	/* of libcamera's Android layer */

/* The rate of all streams, in ns */
constexpr int64_t kFrameDuration = 33333333;

struct CameraInfo {
	std::string id;			/* of libcamera */
	int facing;			/* ANDROID_LENS_FACING_* */
	int orientation;		/* clockwise, to see the picture upright */
	libcamera::Rectangle active;	/* in the coordinates of the sensor */
	std::vector<libcamera::Size> sizes;	/* smallest first */
	bool hasAf;
	bool hasEv;
	bool canZoom;
	float aperture;
	float focalLength;
	::CameraMetadata characteristics{ 128, 32768 };
	std::map<int, ::CameraMetadata> templates;

	/* The size to take from the camera for streams of these sizes, empty if there is none */
	libcamera::Size captureSize(const std::vector<libcamera::Size> &streams) const;
	bool offers(const libcamera::Size &size) const;
};

/* The part of a picture in the middle that has this shape */
libcamera::Rectangle middle(const libcamera::Size &in, const libcamera::Size &shape);

/* The main camera first, then the front one, as many apps just take these */
std::vector<std::unique_ptr<CameraInfo>> readCameras(libcamera::CameraManager &manager);
