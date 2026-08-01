# ETF Momentum Rotation

[![tests](https://github.com/Huang-chenglong/etf-momentum-rotation/actions/workflows/tests.yml/badge.svg)](https://github.com/Huang-chenglong/etf-momentum-rotation/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

一个面向中国 ETF 和通达信日线数据的、显式计入佣金、最低佣金与滑点的动量轮动回测器。

> 这不是微秒级高频交易系统。公开 15 分钟数据上的日内策略在计入现实成本后未通过验证，因此本仓库公开的是换手更低、在个人交易条件下更可执行的 ETF 轮动基线。历史回测不代表未来收益，也不构成投资建议。

## 主要特点

- 信号只使用前一交易日及更早的收盘价，下一交易日开盘执行；
- 支持通达信 `.day` 二进制日线文件，无需上传或重新分发行情数据；
- 训练区间网格选参，随后在完全独立的样本外区间验证；
- 佣金按成交金额计算，并支持每笔最低佣金；
- 滑点按单边 bp 计算，支持同时跑多个压力场景；
- 持仓权重随价格自然漂移，不假设非调仓日可以免费恢复目标权重；
- 输出收益、波动、夏普、回撤、换手、佣金、滑点和期末权益；
- 包含单元测试和 GitHub Actions 持续集成。

## 历史验证摘要

验证数据为本地通达信日线，覆盖 2018-01-02 至 2026-07-22。前 70% 日期用于训练和选参，样本外从 2023-12-25 开始，共 621 个交易日。

共同成本假设：初始资金 1,000,000 元、佣金万 1.5、每笔最低 5 元。两种滑点场景分别独立完成训练选参与样本外验证。

| 样本外指标 | 单边 2 bp | 单边 5 bp |
| --- | ---: | ---: |
| 累计净收益 | 78.06% | 76.98% |
| 年化净收益 | 26.38% | 26.07% |
| 年化波动 | 16.23% | 16.23% |
| 夏普比率（无风险利率按 0） | 1.52 | 1.51 |
| 最大回撤 | -14.50% | -14.56% |
| 期末权益 | 1,780,595 元 | 1,769,823 元 |
| 累计佣金 | 4,532 元 | 4,519 元 |
| 累计滑点 | 5,865 元 | 14,615 元 |
| 累计换手（单边口径） | 20.22 倍 | 20.22 倍 |

同期八只风险 ETF 等权买入持有的样本外净收益约为 60.7%。完整的脱敏指标见 [`results/validation_summary.json`](results/validation_summary.json)。原始行情不随仓库分发。

这些结果只说明策略在指定历史数据和假设下通过了预设门槛。样本外表现明显好于训练期，不能外推为未来仍有约 26% 年化收益。

## 策略逻辑

### 资产池

风险资产：

| 代码 | 名称 |
| --- | --- |
| `510300` | 沪深300ETF |
| `510500` | 中证500ETF |
| `159915` | 创业板ETF |
| `512100` | 中证1000ETF |
| `518880` | 黄金ETF |
| `513100` | 纳指ETF |
| `513500` | 标普500ETF |
| `159920` | 恒生ETF |

防御资产为 `511010` 国债 ETF。

### 调仓规则

默认最优参数每 20 个交易日执行一次：

1. 在交易日收盘后，分别计算每只风险 ETF 的 20 日和 60 日收益率；
2. 将两者取算术平均作为动量得分；
3. 只保留动量得分大于 0 且 120 日收益率大于 0 的 ETF；
4. 最多选择得分最高的 8 只，本次结果相当于持有所有合格品种；
5. 使用最近 60 日收益波动率的倒数分配权重；
6. 如果没有风险 ETF 合格，则持有 `511010`；
7. 信号形成后的下一个交易日开盘成交。

```mermaid
flowchart LR
    A[前一日收盘数据] --> B[计算 20/60 日动量]
    B --> C{动量与 120 日趋势均为正?}
    C -- 是 --> D[按得分选择 ETF]
    D --> E[逆 60 日波动率加权]
    C -- 否且无合格品种 --> F[持有 511010]
    E --> G[下一交易日开盘调仓]
    F --> G
    G --> H[逐笔扣佣金与滑点]
```

## 费用模型

对于账户权益 `E`、资产 `i` 的当前权重 `w_i` 和目标权重 `w_i*`：

```text
成交金额_i = |w_i* - w_i| × E
佣金_i = max(成交金额_i × 0.00015, 5 元)
滑点 = Σ成交金额_i × 单边滑点bp / 10000
净收益 = (1 - (总佣金 + 总滑点) / E) × (1 + 毛收益) - 1
```

最低佣金对每只发生权重变化的 ETF 分别计算。买入和卖出都会产生佣金及滑点。后续费用使用随盈亏变化后的账户权益计算。

固定 2/5 bp 仍然只是可配置的压力测试假设。真正的“真实滑点”需要导入券商成交回报，用委托时基准价格与实际成交均价的差异进行校准，本仓库尚未包含此数据接口。

## 环境要求

- Python 3.10 或更高版本；
- NumPy 1.24+；
- pandas 2.0+；
- 本地通达信日线文件。

## 安装

```bash
git clone https://github.com/Huang-chenglong/etf-momentum-rotation.git
cd etf-momentum-rotation
python -m venv .venv
```

Windows PowerShell：

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install .
```

macOS/Linux：

```bash
source .venv/bin/activate
python -m pip install .
```

## 数据目录

代码直接读取通达信 32 字节日线记录。`--tdx-root` 应指向包含 `vipdoc` 的通达信安装目录：

```text
<tdx-root>/
└── vipdoc/
    ├── sh/lday/
    │   ├── sh510300.day
    │   ├── sh510500.day
    │   └── ...
    └── sz/lday/
        ├── sz159915.day
        └── sz159920.day
```

所需九只 ETF 的文件必须同时存在。原始行情数据可能受到供应商许可约束，因此被 `.gitignore` 排除，也不会上传到本仓库。

## 运行完整验证

安装后可以使用命令行入口：

```powershell
etf-rotation `
  --tdx-root "D:\path\to\tdx" `
  --output-dir ".\output" `
  --initial-capital 1000000 `
  --commission-rate 0.00015 `
  --minimum-commission 5 `
  --slippage-bps 2 5
```

也可以直接运行模块：

```powershell
python -m etf_rotation `
  --tdx-root "D:\path\to\tdx" `
  --output-dir ".\output" `
  --slippage-bps 2 5
```

输出文件为 `output/etf_rotation_validation.json`，主要结构如下：

```text
assumptions
scenarios
  single_side_2_bps
    best_params
    train_metrics
    test_metrics
    equal_weight_buy_and_hold_benchmark
    viability_checks
  single_side_5_bps
data_quality
```

每个滑点场景都会重新遍历参数网格，不会直接复用另一场景选择出的参数。

## 数据质量处理

- 检查缺失品种、重复日期、非正价格和 OHLC 关系异常；
- 将开盘价相对前收盘跳变超过 45% 的机械拆分进行向前连续化；
- 当前验证中识别了 `512100`、`513100` 和 `513500` 的三次拆分跳变；
- 现金分红没有再投资，因此结果不是严格的总回报口径。

## 无未来数据说明

在索引 `t` 形成信号时，代码只读取 `t-1` 及更早的收盘价；收益使用 `t` 开盘到下一交易日开盘的变化。训练区间只参与参数选择，样本外区间不参与排序。

仍需注意：当前 ETF 池由今天可获得的品种构造，存在存续偏差；一次固定的 70/30 划分也不能代替走步式验证。

## 测试

```bash
python -m unittest discover -s tests -v
```

测试覆盖通达信路径规则、二进制解析、拆分连续化、按比例佣金、单笔最低佣金以及滑点计算。GitHub Actions 会在 Python 3.10 和 3.12 上自动运行测试。

## 项目结构

```text
.
├── src/etf_rotation.py          # 数据读取、信号、费用模型、优化和验证
├── tests/test_etf_rotation.py   # 单元测试
├── results/validation_summary.json
├── .github/workflows/tests.yml
├── pyproject.toml
├── CONTRIBUTING.md
└── LICENSE
```

## 当前限制

- 使用日线开盘价加固定滑点，没有订单簿和集合竞价冲击数据；
- 没有 100 份整数手、剩余现金、涨跌停、停牌和成交容量约束；
- 没有处理跨境 ETF 的实时溢价、额度和海外市场错时；
- 最低佣金假设一次资产权重变化对应一笔订单，实际拆单可能增加费用；
- 固定资产池存在存续偏差；
- 现金分红未再投资；
- 参数只进行一次训练/测试切分，尚未完成滚动走步验证；
- 回测没有模拟税费或不同券商的特殊收费规则。

在真实交易前，至少应完成整数手成交、不可交易状态处理、滚动样本外验证，以及一个月以上的模拟盘。随后用真实成交回报估计每只 ETF 在不同时段的滑点分布。

## 免责声明

本项目仅用于软件开发、数据分析和量化研究演示，不提供投资建议、收益承诺或代客交易服务。市场可能造成全部或部分本金损失。使用者应自行核验数据、费用、交易规则和合规要求，并独立承担决策后果。

## License

[MIT](LICENSE)
