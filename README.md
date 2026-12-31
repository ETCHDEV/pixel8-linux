# Waydroid on phones with a Mali GPU and a mainline kernel

One command that makes Android in [Waydroid](https://waydro.id) usable on the Google Pixel 8 with a mainline kernel. It should also help other devices whose Mali GPU uses the `panthor` driver, but only the Pixel 8 was tested.

| | Waydroid alone | with this |
|---|---|---|
| Graphics | Android does not start, the image does not know the GPU | drawn by the GPU, OpenGL ES 3.1 and Vulkan |
| Storage, Files app | hangs, the internal storage is not mounted | works |
| Video and sound | no media plays | works, decoded by the CPU |

## Use
You need a kernel with binder. Linux 7.4 and newer only have the Rust driver, so it needs `CONFIG_RUST` and `CONFIG_ANDROID_BINDER_IPC_RUST`. For the Pixel 8 the kernel is in [ETCHDEV/kernel-mainline](https://github.com/ETCHDEV/kernel-mainline).

```sh
sudo dnf install waydroid        # or the package of your distribution
curl -LO https://github.com/ETCHDEV/waydroid-mali/releases/download/v1/waydroid-setup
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

## What does not work
- **Camera:** the image has no camera service
- **Battery level:** Android always shows 85 %
- 32 bit apps, on phones whose CPU can run them, keep the old Mesa. Not tested
- The Vulkan driver is not finished for this GPU and is switched on anyway. If apps have trouble, remove the line `debug.mesa.pan.i.want.a.broken.vulkan.driver` from `/var/lib/waydroid/waydroid.cfg` and run `waydroid upgrade -o`

Tested on one Pixel 8 with Fedora 45, Linux 7.4, Waydroid 1.6.3 and the image lineage-20.0-20260927 `arm64_only`: the interface with OpenGL and Vulkan, scrolling (544 frames, 0.4 % late, against 189 and 63 % with the CPU), the Files app, a video with sound, 40 seconds of memory shortage. No games were tested.

## Build Mesa yourself
```sh
ANDROID_NDK=/path/to/android-ndk-r30 ./build.sh
```
It downloads Mesa, applies the patch and packs the files. The script `waydroid-setup` only takes the file whose checksum it knows, so change `SHA256=` in it for your own build.

## License
The scripts and the patch are under the MIT license, see `LICENSE`. Mesa is under the MIT license and others, see its [license page](https://docs.mesa3d.org/license.html). The built libraries also contain parts of LLVM's libc++ (Apache-2.0 with LLVM exceptions).
