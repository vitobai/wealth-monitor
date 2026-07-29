# Contributing

欢迎贡献新的渠道解析器、合成账单样本、收益边界测试和安装改进。

## 提交前

1. 不要提交真实账单、数据库、账户编号、姓名、截图或交易金额。
2. 解析问题请使用完全合成或不可逆脱敏的最小样本。
3. 新渠道必须输出统一的产品、事件和持仓快照模型。
4. 新收益逻辑必须说明现金流方向、数据前提和数据不足时的行为。
5. 不要把历史收益包装成自动买卖结论。

运行：

```bash
python -m unittest discover -s tests
python scripts/check_public_tree.py
node --check wealth_monitor/static/app.js
```

解析器贡献请同时增加至少一个合成回归测试，并在 `docs/channel-adapters.md` 中登记渠道和已验证格式。
