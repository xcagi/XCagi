# IM 提示音

Web 与桌面端共用 `useImSounds` 播放入口。默认使用低音量 Sound Kit 原始素材，保留用户的全部声音、仅通知、静音设置及 Web Audio 短音回退。音频随应用打包，无需联网或新增依赖。

## 来源与许可

上游：[Sound Kit by THISUX](https://github.com/thisuxhq/soundkit)，固定提交 [1e1556d](https://github.com/thisuxhq/soundkit/tree/1e1556d7835828a325cf0f4b6cdd68d463164132)。

| 文件 | 上游文件（`low-volume-20db/`） | 用途 |
| --- | --- | --- |
| `im-in.m4a` | `notifications-and-alerts/notification-1.m4a` | 收到消息 |
| `im-send.m4a` | `complete-and-success/success-1.m4a` | 发送成功 |

两段素材均为上游原始 M4A 文件，未经转码；音量档约 −20 dB。版权归 THISUX Private Limited（2026），MIT 许可明确覆盖音频素材，允许商业使用与再分发。原始完整授权文本随资源存放于 [LICENSE.soundkit.txt](./LICENSE.soundkit.txt)，发行时须保留。
