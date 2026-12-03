# 影视仓订阅自动聚合

每天自动抓取多个上游源，剔除「云盘/网盘、官源、需要 token 或 cookie」的站点，
对采集站做一次真实搜索测活，最后输出一份可以直接填进影视仓的订阅地址。

## 目录

```
build.py                   主脚本（只用 Python 标准库，无需 pip install）
sources.json               上游源清单，改这里就能增删
out/index.json             多仓索引 —— 影视仓里填这一条的地址
out/config.json            合并后的单仓（所有源去重合并）
out/configs/*.json         每个上游单独过滤后的仓（想单独用就用这个）
out/report.txt             本次构建明细
.github/workflows/daily.yml 每天 05:00（北京时间）自动跑
```

## 文件里做了什么

1. **拉取**：按 `sources.json` 下载上游配置，遇到 GitHub 直连失败自动换
   gh-proxy.org / ghfast.top 镜像；多仓地址会自动展开一层子仓。
2. **过滤**（`build.py` 里的三条正则）：
   - `api` 命中 `csp_Pan*` / `PanAli` / `PanQuark` 等 → 云盘网盘，删
   - 名字含 `云盘|网盘|盘搜|官源|会员|VIP|付费|扫码|验证码` → 删
   - `ext` 含 `token|cookie|refresh_token` → 删
   - `api` 为空的说明条目 → 删
3. **测活**：对 `type=1` 的采集站真发一次
   `?ac=videolist&wd=庆余年`，返回里没有片名的判死。爬虫类（type=3）
   依赖 jar，没法单独测，保留。
4. **合并**：按接口地址去重；每个站点注入它所属配置的 jar，
   并把 `./xxx.js` 这种相对路径改成绝对地址，避免换仓库后引用失效。
5. **输出**：多仓索引 + 合并单仓 + 各单仓 + 报告。

## 本地跑

```powershell
py -3.12 build.py --check
```

不加 `--check` 会跳过测活，几秒出结果（用来快速验证结构）。

## 发布到 GitHub（三条通道）

1. 新建一个 **public** 仓库（名字随意，例如 `tvbox`）。
2. 把本目录所有文件推上去（包含 `.github/workflows/daily.yml`）。
3. 打开仓库的 Actions 页，允许 workflows，点一次 `Run workflow` 手动跑一遍。
4. 之后每天 05:00 自动更新。

影视仓里填地址（把 `用户名`/`仓库` 换掉）：

```
主用   https://gh-proxy.org/https://raw.githubusercontent.com/用户名/仓库/main/out/index.json
备用   https://fastly.jsdelivr.net/gh/用户名/仓库@main/out/index.json
兜底   https://ghfast.top/https://raw.githubusercontent.com/用户名/仓库/main/out/index.json
```

只想要合并仓、不要多仓，就把 `out/index.json` 换成 `out/config.json`。

## 注意

- jsDelivr 那条会缓存 12 小时，要求实时就用 gh-proxy 那条。
- 采集站本身寿命很短，测活通过率一般在 50% 上下，这是这类源的常态，
  不是脚本的问题。
- 合并仓站点多（当前 700+），影视仓加载会慢一两秒，搜索时站点并发有限，
  想快就用「各单仓」里挑一个用。
- 上游配置里的片源来自第三方采集站，版权归原站所有。
