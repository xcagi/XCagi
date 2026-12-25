import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../../api/mobile_api.dart';
import '../../widgets/we_ui.dart';
import 'package_update_installer.dart';
import '../../policy/mobile_error_policy.dart';

Future<void> runAppUpdateCheck(
  BuildContext context,
  MobileApiClient api, {
  PackageUpdateInstaller installer =
      const PlatformPackageUpdateInstaller(),
}) async {
  try {
    final result = await api.checkForUpdate();
    if (!context.mounted) return;
    if (!result.channelAvailable) {
      _showSnack(context, '当前平台暂未配置应用更新渠道');
      return;
    }
    if (!result.available) {
      _showSnack(context, '已是最新版本');
      return;
    }
    _showUpdatePrompt(context, result, installer);
  } catch (error) {
    if (!context.mounted) return;
    _showSnack(context, mobileErrorText(error, fallback: '检查更新失败，请稍后重试'));
  }
}

void _showUpdatePrompt(
  BuildContext context,
  MobileUpdateCheckResult result,
  PackageUpdateInstaller installer,
) {
  showDialog<void>(
    context: context,
    barrierDismissible: !result.force,
    builder: (dialogContext) {
      var downloading = false;
      var downloadedBytes = 0;
      var totalBytes = 0;
      var statusMessage = '';

      return StatefulBuilder(
        builder: (dialogContext, setDialogState) {
          final content = StringBuffer(result.updatePromptMessage);
          final status = statusMessage.trim();
          if (status.isNotEmpty) {
            content
              ..write('\n')
              ..write(status);
          }

          return WeDialog(
            onDismiss: () {
              if (!result.force && !downloading) {
                Navigator.of(dialogContext).pop();
              }
            },
            title: result.title,
            message: content.toString(),
            progress: downloading && !result.usesStore
                ? LinearProgressIndicator(
                    key: const ValueKey('app_update_progress_bar'),
                    value: totalBytes > 0
                        ? (downloadedBytes / totalBytes).clamp(0.0, 1.0)
                        : null,
                  )
                : null,
            confirmText: downloading ? '下载中' : '去更新',
            dismissText: result.force ? null : '稍后',
            onConfirm: () async {
              if (downloading) return;
              if (result.downloadUrl.trim().isEmpty) {
                setDialogState(() {
                  statusMessage = '更新地址为空';
                });
                if (context.mounted) {
                  _showSnack(context, '更新地址为空');
                }
                return;
              }

              setDialogState(() {
                downloading = true;
                statusMessage = result.usesStore
                    ? '正在打开 ${result.channel.storeName}…'
                    : '正在连接下载服务器…';
              });
              try {
                final message = await installer.startPackageUpdate(
                  result,
                  onProgress: (received, total) {
                    if (!dialogContext.mounted || !downloading) return;
                    setDialogState(() {
                      downloadedBytes = received;
                      totalBytes = total;
                      final mbDone = (received / 1048576).toStringAsFixed(1);
                      if (total > 0) {
                        final percent = (received * 100 / total)
                            .clamp(0, 100)
                            .toStringAsFixed(0);
                        final mbTotal = (total / 1048576).toStringAsFixed(1);
                        statusMessage =
                            '正在下载更新包：$percent%（$mbDone / $mbTotal MB）';
                      } else {
                        statusMessage = '正在下载更新包：已下载 $mbDone MB';
                      }
                    });
                  },
                );
                if (!dialogContext.mounted || !context.mounted) {
                  return;
                }
                final snack = message.isEmpty ? '系统安装器已打开，请确认安装' : message;
                setDialogState(() {
                  downloading = false;
                  statusMessage =
                      snack.contains('系统安装器已打开') ? '系统安装器已打开' : snack;
                });
                _showSnack(context, snack);
                if (!result.force &&
                    (result.usesStore || snack.contains('系统安装器已打开'))) {
                  Navigator.of(dialogContext).pop();
                }
              } catch (error) {
                if (!dialogContext.mounted || !context.mounted) {
                  return;
                }
                setDialogState(() {
                  downloading = false;
                  statusMessage = '安装包更新失败';
                });
                _showSnack(context, _installerErrorMessage(error));
              }
            },
          );
        },
      );
    },
  );
}

void _showSnack(BuildContext context, String message) {
  ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(message)));
}

String _installerErrorMessage(Object error) {
  if (error is PlatformException) {
    final message = error.message?.trim();
    if (message != null && message.isNotEmpty) {
      return mobileErrorText(message, fallback: '安装包安装失败，请稍后重试');
    }
  }
  return mobileErrorText(error, fallback: '安装包安装失败，请稍后重试');
}
