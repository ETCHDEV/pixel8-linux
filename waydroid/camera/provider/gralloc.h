// SPDX-License-Identifier: Apache-2.0
/* A picture buffer of Android, mapped for the CPU */
#pragma once

#include <aidl/android/hardware/common/NativeHandle.h>

#include <cstddef>
#include <cstdint>
#include <memory>

class GraphicBuffer
{
public:
	/* nullptr for a buffer of another kind than those listed in the .cpp */
	static std::shared_ptr<GraphicBuffer> import(const aidl::android::hardware::common::NativeHandle &handle);
	~GraphicBuffer();

	GraphicBuffer(const GraphicBuffer &) = delete;
	GraphicBuffer &operator=(const GraphicBuffer &) = delete;

	/* Around each access: the caches of the CPU have to follow */
	bool begin();
	void end();

	bool isBlob() const { return blob_; }
	uint32_t width() const { return width_; }	/* of a blob: its size in bytes */
	uint32_t height() const { return height_; }
	uint8_t *data() const { return base_; }
	/* Luma and the interleaved chroma, blue first */
	uint8_t *plane(unsigned int i) const { return base_ + offset_[i]; }
	uint32_t stride(unsigned int i) const { return stride_[i]; }

private:
	GraphicBuffer() = default;

	int fd_ = -1;
	uint8_t *base_ = nullptr;
	size_t length_ = 0;
	bool blob_ = false;
	uint32_t width_ = 0, height_ = 0;
	uint32_t stride_[2] = {}, offset_[2] = {};
};
