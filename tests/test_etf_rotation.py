from __future__ import annotations

import unittest
import struct
from pathlib import Path
from unittest.mock import Mock

import pandas as pd

from etf_rotation import (
    ExecutionCostModel,
    adjust_split_discontinuities,
    read_tdx_day,
    tdx_day_path,
)


class EtfRotationTests(unittest.TestCase):
    def test_tdx_path_uses_market_prefix(self) -> None:
        root = Path("D:/tdx")
        self.assertEqual(tdx_day_path(root, "510300"), root / "vipdoc/sh/lday/sh510300.day")
        self.assertEqual(tdx_day_path(root, "159915"), root / "vipdoc/sz/lday/sz159915.day")

    def test_day_parser_returns_ordered_positive_prices(self) -> None:
        path = Mock()
        path.read_bytes.return_value = b"".join(
            (
                struct.pack("<IIIIIfII", 20260105, 1000, 1020, 990, 1010, 100000.0, 10000, 0),
                struct.pack("<IIIIIfII", 20260106, 1010, 1030, 1000, 1020, 110000.0, 11000, 0),
            )
        )
        frame = read_tdx_day(path, "600000")
        self.assertFalse(frame.empty)
        self.assertTrue(frame["date"].is_monotonic_increasing)
        self.assertTrue((frame[["open", "high", "low", "close"]] > 0).all().all())

    def test_split_adjustment_removes_large_mechanical_gap(self) -> None:
        frame = pd.DataFrame(
            {
                "symbol": ["513100", "513100"],
                "date": pd.to_datetime(["2022-01-13", "2022-01-14"]),
                "open": [10.0, 2.0],
                "high": [10.2, 2.1],
                "low": [9.9, 1.9],
                "close": [10.0, 2.0],
            }
        )
        adjusted, actions = adjust_split_discontinuities(frame)
        self.assertEqual(len(actions), 1)
        self.assertAlmostEqual(adjusted.iloc[0]["close"], adjusted.iloc[1]["open"])

    def test_cost_model_applies_rate_and_slippage_to_each_trade(self) -> None:
        model = ExecutionCostModel(
            initial_capital=1_000_000.0,
            commission_rate=0.00015,
            minimum_commission=5.0,
            slippage_bps=2.0,
        )
        current = pd.Series({"a": 0.0, "b": 0.0})
        desired = pd.Series({"a": 0.1, "b": 0.1})

        commission, slippage, turnover = model.trade_costs(current, desired, 1_000_000.0)

        self.assertAlmostEqual(commission, 30.0)
        self.assertAlmostEqual(slippage, 40.0)
        self.assertAlmostEqual(turnover, 0.2)

    def test_cost_model_applies_minimum_commission_per_order(self) -> None:
        model = ExecutionCostModel(
            initial_capital=1_000_000.0,
            commission_rate=0.00015,
            minimum_commission=5.0,
            slippage_bps=5.0,
        )
        current = pd.Series({"a": 0.0, "b": 0.0})
        desired = pd.Series({"a": 0.001, "b": 0.001})

        commission, slippage, turnover = model.trade_costs(current, desired, 1_000_000.0)

        self.assertAlmostEqual(commission, 10.0)
        self.assertAlmostEqual(slippage, 1.0)
        self.assertAlmostEqual(turnover, 0.002)


if __name__ == "__main__":
    unittest.main()
