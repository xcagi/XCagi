import 'package:flutter/material.dart';

const appLauncherIconAsset =
    'android/app/src/main/res/mipmap-xxxhdpi/ic_launcher.png';
const appLauncherForegroundAsset = 'assets/brand/ic_launcher_foreground.png';
const appLauncherForegroundDarkAsset =
    'assets/brand/ic_launcher_foreground_dark.png';

Image appBrandLogo(BuildContext context, {double? size}) => Image.asset(
  Theme.of(context).brightness == Brightness.dark
      ? appLauncherForegroundDarkAsset
      : appLauncherForegroundAsset,
  width: size,
  height: size,
  fit: BoxFit.contain,
);
