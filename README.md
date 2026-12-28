# 钉钉双向桥接（GitHub Actions 版）

把钉钉企业内部应用「小迪助手」的机器人消息，通过 Stream 长连接转发给 Muse，
并在收到消息时立即回复「收到，处理中」。

- `bridge.py`：Stream 长连接程序，运行约 5 小时 40 分后主动退出（退出码 0）
- `.github/workflows/dingtalk-bridge.yml`：每 5 小时定时触发 + 手动触发，
  同一时间只跑一个实例，后续运行排队接力
- `tests/test_bridge.py`：离线单元测试（消息解析 / 转发 payload）

## Lao 需要做的两步

### 1. 建仓库

在 GitHub 新建一个仓库（名字随意，例如 `dingtalk-bridge`），把本目录文件推上去。
**公开还是私有，先看下面「免费额度」一节再决定。**

### 2. 加 Secret

仓库页面 → **Settings → Secrets and variables → Actions → New repository secret**：

| 名字 | 值 |
| --- | --- |
| `DINGTALK_CLIENT_SECRET` | 「小迪助手」的 Client Secret（只填在这里，不要发聊天、不要写进代码） |
| `MUSE_INBOX_URL` | Muse 这边给的接收地址（没有时可以先不加，桥接只打日志并回「收到，处理中」） |

Client ID `dingzjbh71dqnqhb7eb3` 只是应用标识、不是密钥，已写在 workflow 里；
想改的话在同页 **Variables** 里加一个 `DINGTALK_CLIENT_ID` 变量即可覆盖。

## 手动触发

仓库页面 → **Actions → DingTalk Bridge → Run workflow**。
之后每 5 小时会自动续跑；同一时间只有一个实例在跑，新的运行会排队等待，
不会互相抢连接。

## 免费额度（重要取舍）

GitHub Actions 免费额度按仓库可见性不同：

- **私有仓库**：免费账号每月 **2,000 分钟**。
  桥接是长连接程序，24 小时连续运行约 **1,440 分钟/天**，
  一个月约 43,200 分钟。2,000 分钟只够跑约 **1.4 天**，
  之后要么停机、要么按量付费（Linux runner 约 $0.006/分钟，
  连续跑一个月约 $260，不划算）。
- **公开仓库**：标准 runner **免费且不限分钟数**，可以 24 小时连续跑。
  代价是代码公开可见——但代码里没有任何密钥：
  Client Secret 和接收地址都存在 GitHub Secrets 里，不会公开；
  Client ID 本来就是公开标识。公开的只是桥接程序本身。

结论：**想免费 24 小时在线，用公开仓库**；介意代码公开，就只能接受私有仓库
额度耗尽后停机，或换其他托管方式。

其他注意事项：

- 定时任务只在默认分支上生效，且 GitHub 可能延迟几分钟触发，属正常现象。
- 公开仓库若 60 天没有任何活动，GitHub 会自动停用定时任务，
  需要到 Actions 页手动重新启用。
- 单次运行上限 6 小时，程序在 5 小时 40 分主动退出，
  workflow 的 `timeout-minutes: 350` 是兜底。
- 换班间隙（旧实例退出、新实例启动）有几分钟空窗，
  期间发的消息钉钉不会补推，建议避开整点前后 5 小时节点发重要指令，
  或等收到「收到，处理中」再确认。
