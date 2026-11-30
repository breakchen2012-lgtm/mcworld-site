# mcworld-site

MC World personal media website

## 定投跟踪

[VOO / QQQM 定投跟踪页](dca/index.html)（路径仍是 `/dca/`）

每个美国常规交易日收盘后更新。GitHub Actions 在北京时间周二至周六 07:30 运行（`.github/workflows/dca-daily.yml`，UTC 周一至周五 23:30，对应美东收盘之后），执行 `scripts/update_dca.py`，用公开行情重写 `dca/index.html` 并提交。GitHub Pages 随这次提交重新发布。周六、周日美股不开市，所以周日和周一早晨不跑。

行情来自 Yahoo Finance 公开日线的常规时段收盘（`close`，不复权）。买入、股数和已入账分红只读 `dca/ledger.json`，脚本不会编造成交。最后一笔已确认周定投是 2026-09-30（VOO $100.97、QQQM $100.98，第 16 期）。在账本追加确认记录之前，之后各周投入保持 $0。VOO 的 2026-04-01 底仓 $1,336.22 已包含在累计投入里；QQQM 没有定投前持仓。SPY 不在统计内。

要补记一笔已确认的买入：在对应周六的账本行里写上投入金额、累计投入和成交后的股数，并同步 `recent_buys`。没有新行时，该周按 $0 延续上一周的股数。

### 合并后需要的 Actions 权限

工作流使用仓库的 `GITHUB_TOKEN` 把页面提交回默认分支，文件里写了 `permissions: contents: write`。如果仓库把 Actions 权限收成只读，需要在 Settings → Actions → General → Workflow permissions 打开 Read and write permissions，否则定时任务无法推送。如果 `main` 有分支保护、禁止直接推送，还要允许 `github-actions[bot]` 绕过，页面才更新得了。
