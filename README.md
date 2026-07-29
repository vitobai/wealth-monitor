# Wealth Monitor｜理财收益监控

一个本地优先的多渠道理财账本，用个人真实现金流计算可解释的年化收益率。

> A local-first, multi-channel investment ledger that calculates explainable real annualized returns from the investor's own cash flows.

## 为什么做这个项目

很多平台重点展示七日年化、成立以来收益、持有收益或未经现金流调整的累计数字，却不直接回答：

> 我在不同时间投入、赎回、支付费用并收到分红以后，这笔投资的真实年化收益率是多少？

Wealth Monitor 将个人账本和产品市场表现分开：

| 指标 | 回答的问题 | 方法 |
|---|---|---|
| 完整持有期真实年化 | 考虑每次投入和取回后，我实际赚了多少？ | XIRR |
| 个人实际区间收益 | 两次持仓快照之间，我的资金表现如何？ | Modified Dietz |
| 产品市场区间表现 | 产品本身近 1/3/6/12 个月表现如何？ | 公开累计净值 |
| 累计结果 | 投入、取回、分红、市值和利润分别是多少？ | 现金流对账 |

数据不足、现金流不能分类或 XIRR 存在多个可能解时，系统会显示原因，不生成一个具有误导性的年化数值。

## 当前能力

- 支付宝持仓和明细 PDF 解析、幂等导入及母产品归属。
- 招商银行、中信银行及其他渠道通过“补充事实”记录买入、卖出、分红、费用和持仓快照。
- 多用户本地档案隔离；档案不是互联网登录账户。
- XIRR、Modified Dietz、累计收益、公开净值区间收益、回撤与波动率。
- 现金分红、部分赎回、交易费用和跨 TA 转换的显式现金流处理。
- 公开基金净值本地缓存；页面打开不会联网。
- 基于数据质量、真实收益、近期表现和集中度的可解释复盘规则。
- SQLite 一致性备份；真实账本默认保存在代码仓库之外。

支付宝是第一个自动解析渠道。其他渠道共享同一套标准账本模型，可以先人工闭环，后续再增加解析适配器。参见 [渠道接入约定](docs/channel-adapters.md)。

## 快速开始

需要 Python 3.11 或更高版本。

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
wealth-monitor
```

### Windows PowerShell

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
wealth-monitor
```

然后打开 [http://127.0.0.1:8765](http://127.0.0.1:8765)。

服务只允许监听 `127.0.0.1` 或 `localhost`。SQLite 不需要单独启动，停止 Web 服务不会删除数据。

macOS 用户也可以双击 `wealth-monitor-macos.command`，或用它执行
`setup|start|stop|restart|status`。脚本会把专用虚拟环境保存在
`~/.wealth-monitor/venv`，避免代码目录移动或云盘同步影响运行；核心服务仍使用标准 Python 命令。

## 使用虚构数据体验

演示脚本只生成虚构产品和金额：

```bash
python -m examples.create_demo --database ~/.wealth-monitor/demo.sqlite
WEALTH_MONITOR_DB=~/.wealth-monitor/demo.sqlite wealth-monitor
```

Windows PowerShell：

```powershell
python -m examples.create_demo --database "$HOME\.wealth-monitor\demo.sqlite"
$env:WEALTH_MONITOR_DB="$HOME\.wealth-monitor\demo.sqlite"
wealth-monitor
```

不要把自己的数据库、PDF、截图或账单提交到 Issue。需要报告解析问题时，请先构造脱敏样本。

## 数据与联网边界

- 默认数据库：`~/.wealth-monitor/wealth_monitor.sqlite`
- 默认备份目录：`~/.wealth-monitor/backups/`
- 页面加载：只读本地 SQLite，不联网。
- 公开净值：只有点击“获取最新公开数据”时才联网。
- 后台刷新：默认关闭；设置 `WEALTH_MONITOR_AUTO_REFRESH=1` 后启用。
- 私有账户：不保存支付宝或银行的密码、Cookie、Token 或登录态。

当前公开基金适配器读取东方财富网页公开数据，属于可替换的第三方数据源，不应作为交易执行或审计的唯一依据。失败时保留上一次缓存，不使用估算值覆盖。

完整隐私边界参见 [隐私设计](docs/privacy.md)。

## 收益可信度

完整持有期 XIRR 会把买入和费用作为资金流出，把卖出和现金分红作为资金流入，并把截至日持仓市值作为期末价值。结果依赖相关现金流是否完整录入。

系统不会用产品净值反推出每天真实持仓，因为净值无法证明用户是否在期间加仓、减仓或转换。产品净值与个人快照始终分开保存和展示。

公式、现金流方向和异常处理参见 [收益计算方法](docs/returns-methodology.md)。

## 测试

```bash
python -m unittest discover -s tests
python scripts/check_public_tree.py
node --check wealth_monitor/static/app.js
```

测试全部使用合成数据，不依赖个人账本。

## 项目结构

```text
wealth_monitor/       FastAPI、账本、解析、收益与前端
tests/                合成回归测试
examples/             虚构演示数据生成器
docs/                 收益、渠道、隐私和系统设计
scripts/              发布前隐私检查
```

## 贡献

目前缺少不同渠道和不同版本账单的公开样本。欢迎贡献：

- 脱敏或完全合成的账单格式；
- 新渠道解析器；
- 现金流、分红、转换和费用的边界测试；
- 不同系统下的安装反馈。

提交前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告。

## 声明

本项目用于个人账本整理和历史数据复盘，不构成投资建议，不保证第三方数据的完整性、及时性或准确性。详见 [DISCLAIMER.md](DISCLAIMER.md)。

## License

Apache License 2.0
