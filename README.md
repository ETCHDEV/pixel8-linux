# Waydroid on phones with a Mali GPU and a mainline kernel

One command that makes Android in [Waydroid](https://waydro.id) usable on the Google Pixel 8 with a mainline kernel. It should also help other devices whose Mali GPU uses the `panthor` driver, but only the Pixel 8 was tested.

| | Waydroid alone | with this |
|---|---|---|
| Graphics | Android does not start, the image does not know the GPU | drawn by the GPU, OpenGL ES 3.1 and Vulkan |
| Storage, Files app | hangs, the internal storage is not mounted | works |
| Video and sound | no media plays | works, decoded by the CPU |
| Recording a video | the app crashes | works |
| Cameras, Google Tensor phones only | none | photos, video, autofocus, zoom |

## Use
You need a kernel with binder. Linux 7.4 and newer only have the Rust driver, so it needs `CONFIG_RUST` and `CONFIG_ANDROID_BINDER_IPC_RUST`. For the Pixel 8 the kernel is in [ETCHDEV/kernel-mainline](https://github.com/ETCHDEV/kernel-mainline).

```sh
sudo dnf install waydroid        # or the package of your distribution
curl -LO https://github.com/ETCHDEV/waydroid-mali/releases/download/v2/waydroid-setup
chmod +x waydroid-setup
./waydroid-setup
```

If Waydroid has no Android yet, it offers to download it (about 1 GB). Then open Waydroid.

- Run it again after `waydroid upgrade`
- `./waydroid-setup --undo` takes everything out again. Your apps and files in Android stay
- It only changes Waydroid's settings and its overlay folder, not the Android image

## What it fixes
1. **Storage and media.** The `arm64_only` image names the service `android.hardware.media.omx` in `etc/vintf/manifest.xml`, but does not have it. Android's MediaProvider waits for it for ever, so the storage is never mounted. The script takes the name out of the list
2. **Graphics.** The image has Mesa 26.0. The Mali-G715 of the Pixel 8 needs 26.3. The script adds Mesa 26.3.2, built for Android 13
3. **Mesa in Android's media service.** Mesa sets a scheduling policy that the sandbox of the service does not allow, and Android ends the process. The patch in `patches/` leaves that call out on Android

4. **Photos of apps.** Waydroid maps a photo as one row of pixels, and pictures with their width as the stride. The Mali driver refuses that for photos over 4 KB and for widths that 64 does not divide. The second patch of Mesa takes any shape, as only the CPU reads these
5. **Recording videos.** Without the service of number 1 Android's media code crashes. A setting makes it use its own code instead
6. **Cameras.** Waydroid only hands `/dev/video*` to Android, and the image has no camera service. The script adds the other device files and a camera service made for this, see `camera/`

## Cameras
`camera/provider` is Android's camera service (`ICameraProvider`) on top of [libcamera](https://libcamera.org). It takes one stream of the camera and makes from it what each app wants. libcamera only runs while an app has a camera open, and nothing runs outside of Android.

It is only installed on phones with a Google Tensor chip whose kernel and libcamera support the cameras. This is the [libcamera of Trijal08](https://github.com/Trijal08/libcamera) with a small patch. Tested on one Pixel 8:
- all three cameras: preview, photos up to 4000x3000, video in 1080p with 30 pictures per second, zoom, exposure compensation, autofocus, up to three streams at once
- a camera that Linux uses is busy for Android, and the other way round

Missing: flash, focus on the point that was tapped, more than 30 pictures per second, raw photos. Macro mode is offered, how close it gets was not measured. Browsers and apps that use the old camera interface were not tried. The colours are not calibrated for these sensors.

## What does not work
- **Battery level:** Android always shows 85 %
- 32 bit apps, on phones whose CPU can run them, keep the old Mesa. Not tested
- The Vulkan driver is not finished for this GPU and is switched on anyway. If apps have trouble, remove the line `debug.mesa.pan.i.want.a.broken.vulkan.driver` from `/var/lib/waydroid/waydroid.cfg` and run `waydroid upgrade -o`

Tested on one Pixel 8 with Fedora 45, Linux 7.4, Waydroid 1.6.3 and the image lineage-20.0-20260927 `arm64_only`: the interface with OpenGL and Vulkan, scrolling (544 frames, 0.4 % late, against 189 and 63 % with the CPU), the Files app, a video with sound, 40 seconds of memory shortage, the camera app and recording from each camera. No games were tested.

## Build Mesa yourself
```sh
ANDROID_NDK=/path/to/android-ndk-r30 ./build.sh
```
It downloads Mesa, applies the patch and packs the files. The script `waydroid-setup` only takes the file whose checksum it knows, so change `SHA256=` in it for your own build.

## Build the camera service yourself
Put these into one folder `W`:
| Folder | What |
|---|---|
| `libcamera` | Trijal08/libcamera at commit `e70da9c0b78c569f5d080d35b9f9d9fe24c7a233`, with `camera/patches/0001-libcamera-for-android.patch` |
| `src/libexif`, `src/libjpeg-turbo`, `src/libyaml`, `src/libyuv` | libexif 0.6.26, libjpeg-turbo 3.1.4.1, libyaml 0.2.5, libyuv at `6067afde563c3946eebd94f146b3824ab7a97a9c` |
| `aidl-src` | from `platform/hardware/interfaces` of `android-13.0.0_r1`: `camera/{provider,device,common,metadata}/aidl`, `common/aidl`, `common/fmq/aidl`, `graphics/common/aidl` |
| `ndkcpp/android` | from `platform/frameworks/native/libs/binder/ndk` of the same tag: the headers of `include_cpp/android` and `include_platform/android` |

```sh
export W=/path/to/W ANDROID_NDK=/path/to/android-ndk-r30 AIDL=/path/to/build-tools/33.0.2/aidl
for i in camera/[1-4]-*.sh; do $i; done
```
`camera/tests` has the programs that were used for testing. Here too the checksum in `waydroid-setup` has to match.

## License
The scripts and the patches of Mesa are under the MIT license, see `LICENSE`. The camera service in `camera/provider` is under Apache-2.0. The patch of libcamera is under the license of the files it changes, mostly LGPL-2.1-or-later, and the camera package contains libcamera (LGPL-2.1-or-later), libexif (LGPL-2.1-or-later), libjpeg-turbo, libyaml and libyuv (BSD and MIT like). Mesa is under the MIT license and others, see its [license page](https://docs.mesa3d.org/license.html). The built libraries also contain parts of LLVM's libc++ (Apache-2.0 with LLVM exceptions).
