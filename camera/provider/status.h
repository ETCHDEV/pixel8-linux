// SPDX-License-Identifier: Apache-2.0
#pragma once

#include <aidl/android/hardware/camera/common/Status.h>
#include <android/binder_auto_utils.h>

using aidl::android::hardware::camera::common::Status;

inline ndk::ScopedAStatus failed(Status s)
{
	return ndk::ScopedAStatus::fromServiceSpecificError(static_cast<int32_t>(s));
}
