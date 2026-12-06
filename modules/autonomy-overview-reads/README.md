# 自治总览的两个旧请求包装

管理端自治页现在通过一次 `fetchAutonomyOverview()` 读取部署事件和运营指标。原来分别请求这两组数据的前端方法没有生产调用方，移入此处留存。独立 HTTP 接口仍提供给已授权的调用方。页面继续使用 `AutonomyDeployEvent` 类型。

原文件为 `xc/admin-console/src/api/xcmaxAdmin.ts`，基线 `4fc3c29fd8c3b21d06e1dcdca93828c24a49b218`，原 Git blob 为 `878023901712f1e9672f535581249721b7254caa`。如需恢复，将代码块原样插入 `xcmaxAdminApi` 的 `fetchAutonomyGithubItems` 方法之前。代码块保留最后一个换行，片段的 SHA-256 为 `bc20b57d29a119cf2eef02390dae20b9698ed81b2d48e48191f2582c24b18bc3`。

```typescript
  fetchAutonomyDeployEvents(params: { limit?: number; since_cursor?: string } = {}) {
    return api.get<{ ok: boolean; items?: AutonomyDeployEvent[]; count?: number }>(
      '/api/xcmax/admin/autonomy/deploy-events',
      params,
    );
  },
  fetchAutonomyOperatingMetrics() {
    return api.get<Record<string, unknown>>('/api/xcmax/admin/autonomy/operating-metrics');
  },
```
