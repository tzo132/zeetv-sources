# ZeeTV 个人 GitHub 源自动同步与测活模板

把本目录下的全部文件直接推送到你自己的 GitHub **公开仓库**（例如 `你的用户名/zeetv-sources`），即可实现「手机随时改源 + GitHub Actions 每天凌晨自动测活 + 上车打开 ZeeTV 自动静默同步」。

## 3 步启用

1. **上传到个人 GitHub 仓库**：
   在 GitHub 新建一个公开仓库（如 `zeetv-sources`），将本目录中的 `sources.json`、`scripts/probe_sources.py` 和 `.github/workflows/update-sources.yml` 传上去。
2. **开启定时测活（可选但强烈推荐）**：
   进入仓库的 **Actions** 页签，启用 `Update ZeeTV Sources` 工作流，可点一次 `Run workflow` 立即验证。脚本会自动剔除 404/超时源并按响应延迟排序；也可在 `scripts/probe_sources.py` 的 `UPSTREAM_VOD_JSON_URLS` 中填入第三方 MoonTV/LunaTV 的 `config.json` 地址自动合并。
3. **在车机 ZeeTV 绑定一次**：
   打开 **ZeeTV → 设置 → GitHub / 云端订阅自动同步**，粘贴你的链接：
   ```text
   https://github.com/你的用户名/zeetv-sources/blob/main/sources.json
   ```
   打开 **「启动时自动静默同步」** 和 **「以云端为准覆盖本地源」**，点击 **「保存并立即同步」** 即可。

> ZeeTV 现已同时原生兼容 LibreTV/ZeeTV（`sources` + `liveSources`）、MoonTV/LunaTV（`api_site` 与 Base58 订阅）以及 TVBox（`sites` + `lives`）格式，且自动在 `raw.githubusercontent.com` 与 `cdn.jsdelivr.net` 间容错切换。
