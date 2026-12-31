// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <android/log.h>

#define ALOGE(...) __android_log_print(ANDROID_LOG_ERROR, "camera-libcamera", __VA_ARGS__)
#define ALOGW(...) __android_log_print(ANDROID_LOG_WARN, "camera-libcamera", __VA_ARGS__)
#define ALOGI(...) __android_log_print(ANDROID_LOG_INFO, "camera-libcamera", __VA_ARGS__)
