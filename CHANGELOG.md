# Changelog

## Unreleased

## v0.1.1 - 2026-12-22

### 中文
- 紫鸟通道改用 `ziniao-cli`(需 1.3 或以上)。旧命令 `zn-open-eco` 已被紫鸟官方并入并卸载,旧版本工具装了新 CLI 后会识别不到紫鸟。
- 自动创建并复用新版要求的任务会话;已有会话可用环境变量 `ZINIAO_CLI_SESSION` 传入。
- 升级方法:`npm install -g @ziniao-open/cli`,原来的 API Key 不用重配。

### English
- The Ziniao channel now uses `ziniao-cli` (1.3 or later). Ziniao merged the old `zn-open-eco` command into it and removes the old one on upgrade.
- Task sessions required by the new CLI are created and reused automatically. Set `ZINIAO_CLI_SESSION` to use an existing one.
- To upgrade, run `npm install -g @ziniao-open/cli`. The saved API key keeps working.

## v0.1.0 - 2026-11-05

### 中文
- 首个公开版本:CSV/JSON 导入、店铺逐项校验、预览、人工确认、建品、回读。
- 通道自动识别:紫鸟 SP-API 代理、直连 SP-API(未实测)、类目模板 xlsx、假通道。
- 产品类型判定:规则库、亚马逊推荐、同类竞品投票;判不准停下给人选。
- 缺项自动生成:给了就用,没给就生成,进待校验清单。

### English
- First public release: CSV/JSON import, per-item store checks, preview, human confirmation, listing creation and readback.
- Automatic channel detection: Ziniao SP-API proxy, direct SP-API (untested on live), flat-file xlsx, fake channel.
- Product type classification: rule library, Amazon recommendation and competitor vote; stops for a human when unsure.
- Missing field generation: given values are kept, missing ones are generated and listed for review.
