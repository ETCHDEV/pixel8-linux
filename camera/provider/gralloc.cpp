// SPDX-License-Identifier: Apache-2.0
/*
 * The buffers of minigbm, which Waydroid uses with every GPU that Mesa drives.
 * Its handle says where the planes are. Going through Android's mapper instead
 * would load the whole graphics stack into this process.
 */
#include "gralloc.h"
#include "log.h"

#include <cerrno>
#include <cstring>
#include <linux/dma-buf.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

namespace {

/* struct cros_gralloc_handle, in words behind the header of a native handle */
enum {
	kFd = 0,
	kStride = 5,
	kOffset = 9,
	kSize = 13,
	kWidth = 18,
	kHeight = 19,
	kFormat = 20,
	kModifier = 22,
	kMagic = 26,
	kPlanes = 30,
	kWords = 35,
};

constexpr uint32_t kMagicValue = 0xabcddcba;

constexpr uint32_t fourcc(char a, char b, char c, char d)
{
	return uint32_t(a) | uint32_t(b) << 8 | uint32_t(c) << 16 | uint32_t(d) << 24;
}
constexpr uint32_t kNV12 = fourcc('N', 'V', '1', '2');
constexpr uint32_t kR8 = fourcc('R', '8', ' ', ' ');

int sync(int fd, uint64_t flags)
{
	struct dma_buf_sync s = { .flags = flags | DMA_BUF_SYNC_RW };
	int ret;

	do {
		ret = ioctl(fd, DMA_BUF_IOCTL_SYNC, &s);
	} while (ret && (errno == EINTR || errno == EAGAIN));
	return ret;
}

} /* namespace */

std::shared_ptr<GraphicBuffer>
GraphicBuffer::import(const aidl::android::hardware::common::NativeHandle &handle)
{
	uint32_t w[kWords] = {};
	size_t fds = handle.fds.size();

	if (!fds || fds + handle.ints.size() != kWords) {
		ALOGE("not a buffer of minigbm: %zu fds, %zu ints", fds, handle.ints.size());
		return nullptr;
	}
	for (size_t i = fds; i < kWords; i++)
		w[i] = handle.ints[i - fds];

	const bool blob = w[kFormat] == kR8 && w[kHeight] == 1;
	if (w[kMagic] != kMagicValue || w[kModifier] || w[kModifier + 1] ||
	    (!blob && (w[kFormat] != kNV12 || w[kPlanes] < 2))) {
		ALOGE("unknown buffer: format %#x, %ux%u, modifier %#x%08x", w[kFormat],
		      w[kWidth], w[kHeight], w[kModifier + 1], w[kModifier]);
		return nullptr;
	}

	std::shared_ptr<GraphicBuffer> b(new GraphicBuffer);
	b->blob_ = blob;
	b->width_ = w[kWidth];
	b->height_ = w[kHeight];
	for (unsigned int i = 0; i < 2; i++) {
		b->stride_[i] = w[kStride + i];
		b->offset_[i] = w[kOffset + i];
	}

	/* All planes are in the first one, another fd at the end has only properties */
	b->fd_ = dup(handle.fds[kFd].get());
	off_t length = lseek(b->fd_, 0, SEEK_END);

	uint64_t need = blob ? b->width_ :
		std::max(uint64_t(b->offset_[0]) + uint64_t(b->stride_[0]) * b->height_,
			 uint64_t(b->offset_[1]) + uint64_t(b->stride_[1]) * ((b->height_ + 1) / 2));
	if (length <= 0 || uint64_t(length) < need || !b->width_ ||
	    (!blob && (b->stride_[0] < b->width_ || b->stride_[1] < b->width_))) {
		ALOGE("a buffer of %ux%u has only %lld bytes", b->width_, b->height_, (long long)length);
		return nullptr;
	}

	void *p = mmap(nullptr, length, PROT_READ | PROT_WRITE, MAP_SHARED, b->fd_, 0);
	if (p == MAP_FAILED) {
		ALOGE("cannot map a buffer: %s", strerror(errno));
		return nullptr;
	}
	b->base_ = static_cast<uint8_t *>(p);
	b->length_ = length;
	return b;
}

GraphicBuffer::~GraphicBuffer()
{
	if (base_)
		munmap(base_, length_);
	if (fd_ >= 0)
		close(fd_);
}

bool GraphicBuffer::begin()
{
	return !sync(fd_, DMA_BUF_SYNC_START);
}

void GraphicBuffer::end()
{
	sync(fd_, DMA_BUF_SYNC_END);
}
