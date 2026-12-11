# coating-industry（涂料行业包）

中性行业 Mod：行业词汇与通用门面；**不含**账号定制菜单与 AI 员工。

- 中性 mod id：`coating-industry`
- 账号定制：`sz-qsm-pro`（见 `config/customer_delivery.json`）
- Legacy alias 映射见 `config/industry_mod_aliases.json`

安装完整行业包或定制包时解压到 `xc/mods/` 并执行 `python xc/scripts/dev/mods_ssot.py sync`。

## 成品批次经销交付

沿原企业主账号授权及共享交接事务登记 ERP 出货单号、成品及批次和签收凭证。包装桶的应交量、验收量、差异量须分别为整数；散装千克继续支持三位小数。历史分数桶单据及回执不自动取整、不删除；原请求可幂等读回，若历史任一回执为分数桶，即使合计为整数也不得新增回执，须核对原凭证。原差异处置和历史读取保持可用。本工作台仅登记业务凭证，不证明 ERP 原单、实际批次质量放行、库存过账或客户签章真实性。
