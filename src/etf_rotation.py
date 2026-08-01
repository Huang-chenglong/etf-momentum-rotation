from __future__ import annotations

import argparse
import json
import math
import struct
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd


RISK_ASSETS = (
    "510300",  # 沪深300ETF
    "510500",  # 中证500ETF
    "159915",  # 创业板ETF
    "512100",  # 中证1000ETF
    "518880",  # 黄金ETF
    "513100",  # 纳指ETF
    "513500",  # 标普500ETF
    "159920",  # 恒生ETF
)
DEFENSIVE_ASSET = "511010"  # 国债ETF
ALL_ASSETS = RISK_ASSETS + (DEFENSIVE_ASSET,)
SCORE_HORIZONS = {
    "20_60": (20, 60),
    "60_120": (60, 120),
    "20_60_120": (20, 60, 120),
}


@dataclass(frozen=True)
class RotationParams:
    score_mode: str
    top_k: int
    rebalance_days: int
    require_long_trend: bool
    weighting: str


@dataclass(frozen=True)
class ExecutionCostModel:
    initial_capital: float
    commission_rate: float
    minimum_commission: float
    slippage_bps: float

    def trade_costs(
        self,
        current_weights: pd.Series,
        desired_weights: pd.Series,
        equity: float,
    ) -> tuple[float, float, float]:
        traded_values = (desired_weights - current_weights).abs() * equity
        traded_values = traded_values[traded_values > 1e-8]
        if traded_values.empty:
            return 0.0, 0.0, 0.0
        commissions = (traded_values * self.commission_rate).clip(lower=self.minimum_commission)
        commission = float(commissions.sum())
        slippage = float(traded_values.sum() * self.slippage_bps / 10_000.0)
        turnover = float(traded_values.sum() / equity)
        return commission, slippage, turnover


@dataclass(frozen=True)
class RotationMetrics:
    observations: int
    rebalances: int
    total_turnover: float
    total_return: float
    annualized_return: float
    annualized_volatility: float
    sharpe: float
    max_drawdown: float
    positive_month_ratio: float
    ending_equity: float
    total_commission: float
    total_slippage: float


def tdx_day_path(root: Path, symbol: str) -> Path:
    market = "sh" if symbol.startswith(("5", "6")) else "sz"
    return root / "vipdoc" / market / "lday" / f"{market}{symbol}.day"


def read_tdx_day(path: Path, symbol: str) -> pd.DataFrame:
    raw = path.read_bytes()
    if len(raw) % 32:
        raise ValueError(f"invalid TDX day file size: {path}")
    records = []
    for date, open_, high, low, close, amount, volume, _ in struct.iter_unpack("<IIIIIfII", raw):
        records.append(
            {
                "symbol": symbol,
                "date": pd.to_datetime(str(date), format="%Y%m%d", errors="coerce"),
                "open": open_ / 100.0,
                "high": high / 100.0,
                "low": low / 100.0,
                "close": close / 100.0,
                "amount": float(amount),
                "volume": int(volume),
            }
        )
    frame = pd.DataFrame.from_records(records).dropna(subset=["date"])
    return frame.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)


def adjust_split_discontinuities(
    frame: pd.DataFrame,
    threshold: float = 0.45,
) -> tuple[pd.DataFrame, list[dict[str, object]]]:
    adjusted_frames: list[pd.DataFrame] = []
    actions: list[dict[str, object]] = []
    price_columns = ["open", "high", "low", "close"]
    for symbol, group in frame.groupby("symbol", sort=False):
        data = group.sort_values("date").reset_index(drop=True).copy()
        gap_ratio = data["open"] / data["close"].shift(1)
        for index in np.flatnonzero((gap_ratio - 1.0).abs().fillna(False).to_numpy() > threshold):
            multiplier = float(gap_ratio.iloc[index])
            data.loc[: index - 1, price_columns] *= multiplier
            actions.append(
                {
                    "symbol": symbol,
                    "date": data.at[index, "date"].date().isoformat(),
                    "raw_open_to_previous_close_ratio": multiplier,
                }
            )
        adjusted_frames.append(data)
    return pd.concat(adjusted_frames, ignore_index=True), actions


def load_tdx_universe(root: Path) -> tuple[pd.DataFrame, dict[str, object]]:
    frames: list[pd.DataFrame] = []
    missing: list[str] = []
    for symbol in ALL_ASSETS:
        path = tdx_day_path(root, symbol)
        if not path.is_file():
            missing.append(symbol)
            continue
        frames.append(read_tdx_day(path, symbol))
    if missing:
        raise RuntimeError(f"missing TDX daily files: {', '.join(missing)}")
    raw_combined = pd.concat(frames, ignore_index=True)
    combined, split_adjustments = adjust_split_discontinuities(raw_combined)
    invalid_ohlc = int(
        (
            (combined["low"] > combined[["open", "close"]].min(axis=1))
            | (combined["high"] < combined[["open", "close"]].max(axis=1))
            | (combined[["open", "high", "low", "close"]] <= 0).any(axis=1)
        ).sum()
    )
    duplicates = int(combined.duplicated(["symbol", "date"]).sum())
    quality = {
        "rows": int(len(combined)),
        "symbols": int(combined["symbol"].nunique()),
        "first_date": combined["date"].min().date().isoformat(),
        "last_date": combined["date"].max().date().isoformat(),
        "duplicate_rows": duplicates,
        "invalid_ohlc_rows": invalid_ohlc,
        "missing_symbols": missing,
        "source": str(root / "vipdoc"),
        "price_adjustment": "mechanical gaps above 45% are split-adjusted; cash distributions are not reinvested",
        "split_adjustments": split_adjustments,
        "usable": not duplicates and not invalid_ohlc and not missing,
    }
    return combined, quality


def _price_matrices(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    opens = frame.pivot(index="date", columns="symbol", values="open").sort_index()
    closes = frame.pivot(index="date", columns="symbol", values="close").sort_index()
    common = opens.dropna(subset=list(ALL_ASSETS)).index.intersection(
        closes.dropna(subset=list(ALL_ASSETS)).index
    )
    return opens.loc[common, list(ALL_ASSETS)], closes.loc[common, list(ALL_ASSETS)]


def simulate_rotation(
    frame: pd.DataFrame,
    params: RotationParams,
    cost_model: ExecutionCostModel,
    start_date: pd.Timestamp | None = None,
    end_date: pd.Timestamp | None = None,
) -> pd.DataFrame:
    opens, closes = _price_matrices(frame)
    horizons = SCORE_HORIZONS[params.score_mode]
    warmup = max(max(horizons), 120 if params.require_long_trend else 0)
    start_index = warmup + 1
    if start_date is not None:
        eligible = np.flatnonzero(opens.index >= start_date)
        if len(eligible) == 0:
            return pd.DataFrame()
        start_index = max(start_index, int(eligible[0]))
    end_index = len(opens) - 1
    if end_date is not None:
        eligible = np.flatnonzero(opens.index <= end_date)
        if len(eligible) == 0:
            return pd.DataFrame()
        end_index = min(end_index, int(eligible[-1]))
    if start_index >= end_index:
        return pd.DataFrame()

    current = pd.Series(0.0, index=ALL_ASSETS)
    equity = cost_model.initial_capital
    rows: list[dict[str, object]] = []
    rebalance_count = 0
    for index in range(start_index, end_index):
        turnover = 0.0
        commission = 0.0
        slippage = 0.0
        if (index - start_index) % params.rebalance_days == 0:
            signal_index = index - 1
            score_parts = [
                closes.iloc[signal_index][list(RISK_ASSETS)]
                / closes.iloc[signal_index - horizon][list(RISK_ASSETS)]
                - 1.0
                for horizon in horizons
            ]
            scores = sum(score_parts) / len(score_parts)
            eligible_scores = scores[scores > 0]
            if params.require_long_trend:
                long_trend = (
                    closes.iloc[signal_index][list(RISK_ASSETS)]
                    / closes.iloc[signal_index - 120][list(RISK_ASSETS)]
                    - 1.0
                )
                eligible_scores = eligible_scores[long_trend.loc[eligible_scores.index] > 0]
            desired = pd.Series(0.0, index=ALL_ASSETS)
            selected = eligible_scores.nlargest(params.top_k).index
            if len(selected):
                if params.weighting == "inverse_volatility":
                    recent_returns = closes.iloc[signal_index - 60 : signal_index + 1][selected].pct_change()
                    inverse_volatility = 1.0 / recent_returns.std(ddof=1).replace(0, np.nan)
                    inverse_volatility = inverse_volatility.replace([np.inf, -np.inf], np.nan).dropna()
                    if len(inverse_volatility):
                        desired.loc[inverse_volatility.index] = inverse_volatility / inverse_volatility.sum()
                    else:
                        desired.loc[selected] = 1.0 / len(selected)
                else:
                    desired.loc[selected] = 1.0 / len(selected)
            else:
                desired.loc[DEFENSIVE_ASSET] = 1.0
            commission, slippage, turnover = cost_model.trade_costs(current, desired, equity)
            current = desired
            rebalance_count += 1
        open_return = opens.iloc[index + 1] / opens.iloc[index] - 1.0
        gross_return = float((current * open_return).sum())
        transaction_cost_rate = (commission + slippage) / equity
        net_return = (1.0 - transaction_cost_rate) * (1.0 + gross_return) - 1.0
        equity *= 1.0 + net_return
        rows.append(
            {
                "date": opens.index[index],
                "net_return": net_return,
                "gross_return": gross_return,
                "turnover": turnover,
                "commission": commission,
                "slippage": slippage,
                "equity": equity,
                "rebalanced": turnover > 0,
                "rebalance_sequence": rebalance_count,
            }
        )
        gross_growth = current * (1.0 + open_return)
        if 1.0 + gross_return > 0:
            current = gross_growth / (1.0 + gross_return)
    return pd.DataFrame.from_records(rows)


def rotation_metrics(daily: pd.DataFrame) -> RotationMetrics:
    if daily.empty:
        return RotationMetrics(0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    returns = daily.set_index("date")["net_return"].astype(float)
    equity = (1.0 + returns).cumprod()
    total_return = float(equity.iloc[-1] - 1.0)
    years = len(returns) / 252.0
    annualized_return = float((1.0 + total_return) ** (1.0 / years) - 1.0)
    annualized_volatility = float(returns.std(ddof=1) * math.sqrt(252))
    sharpe = float(returns.mean() / returns.std(ddof=1) * math.sqrt(252)) if returns.std(ddof=1) > 0 else 0.0
    drawdown = equity / equity.cummax() - 1.0
    monthly = returns.groupby(returns.index.to_period("M")).apply(lambda values: (1.0 + values).prod() - 1.0)
    return RotationMetrics(
        observations=int(len(returns)),
        rebalances=int(daily["rebalance_sequence"].max()),
        total_turnover=float(daily["turnover"].sum()),
        total_return=total_return,
        annualized_return=annualized_return,
        annualized_volatility=annualized_volatility,
        sharpe=sharpe,
        max_drawdown=float(drawdown.min()),
        positive_month_ratio=float((monthly > 0).mean()),
        ending_equity=float(daily["equity"].iloc[-1]),
        total_commission=float(daily["commission"].sum()),
        total_slippage=float(daily["slippage"].sum()),
    )


def equal_weight_buy_and_hold(
    frame: pd.DataFrame,
    start_date: pd.Timestamp,
    cost_model: ExecutionCostModel,
) -> pd.DataFrame:
    opens, _ = _price_matrices(frame)
    opens = opens.loc[opens.index >= start_date, list(RISK_ASSETS)]
    if len(opens) < 2:
        return pd.DataFrame()
    normalized = opens / opens.iloc[0]
    portfolio_value = normalized.mean(axis=1)
    gross_returns = portfolio_value.pct_change().iloc[1:]
    returns = gross_returns.copy()
    initial_weights = pd.Series(0.0, index=ALL_ASSETS)
    desired_weights = pd.Series(0.0, index=ALL_ASSETS)
    desired_weights.loc[list(RISK_ASSETS)] = 1.0 / len(RISK_ASSETS)
    commission, slippage, turnover = cost_model.trade_costs(
        initial_weights,
        desired_weights,
        cost_model.initial_capital,
    )
    cost_rate = (commission + slippage) / cost_model.initial_capital
    returns.iloc[0] = (1.0 - cost_rate) * (1.0 + returns.iloc[0]) - 1.0
    equity = cost_model.initial_capital * (1.0 + returns).cumprod()
    return pd.DataFrame(
        {
            "date": returns.index,
            "net_return": returns.to_numpy(),
            "gross_return": gross_returns.to_numpy(),
            "turnover": [turnover] + [0.0] * (len(returns) - 1),
            "commission": [commission] + [0.0] * (len(returns) - 1),
            "slippage": [slippage] + [0.0] * (len(returns) - 1),
            "equity": equity.to_numpy(),
            "rebalanced": [True] + [False] * (len(returns) - 1),
            "rebalance_sequence": 1,
        }
    )


def parameter_grid() -> Iterable[RotationParams]:
    for score_mode in SCORE_HORIZONS:
        for top_k in (2, 3, len(RISK_ASSETS)):
            for rebalance_days in (10, 20):
                for require_long_trend in (False, True):
                    for weighting in ("equal", "inverse_volatility"):
                        yield RotationParams(
                            score_mode,
                            top_k,
                            rebalance_days,
                            require_long_trend,
                            weighting,
                        )


def _selection_score(metrics: RotationMetrics) -> float:
    if metrics.observations < 500 or metrics.rebalances < 20:
        return -1_000.0
    return metrics.sharpe + metrics.positive_month_ratio - abs(min(metrics.max_drawdown, 0.0))


def optimize_and_validate(
    frame: pd.DataFrame,
    cost_model: ExecutionCostModel,
) -> dict[str, object]:
    opens, _ = _price_matrices(frame)
    dates = opens.index
    split_date = dates[int(len(dates) * 0.70)]
    candidates: list[tuple[float, RotationParams, RotationMetrics]] = []
    for params in parameter_grid():
        daily = simulate_rotation(
            frame,
            params,
            cost_model=cost_model,
            end_date=split_date - pd.Timedelta(days=1),
        )
        metrics = rotation_metrics(daily)
        candidates.append((_selection_score(metrics), params, metrics))
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_params, train_metrics = candidates[0]
    test_daily = simulate_rotation(
        frame,
        best_params,
        cost_model=cost_model,
        start_date=split_date,
    )
    test_metrics = rotation_metrics(test_daily)
    benchmark = rotation_metrics(
        equal_weight_buy_and_hold(frame, split_date, cost_model)
    )
    viability_checks = {
        "oos_history_at_least_2_years": test_metrics.observations >= 504,
        "oos_total_return_positive": test_metrics.total_return > 0,
        "oos_sharpe_at_least_0_8": test_metrics.sharpe >= 0.8,
        "oos_max_drawdown_below_25pct": test_metrics.max_drawdown >= -0.25,
        "oos_positive_month_ratio_at_least_half": test_metrics.positive_month_ratio >= 0.5,
        "oos_ending_equity_above_initial": test_metrics.ending_equity > cost_model.initial_capital,
        "train_total_return_positive": train_metrics.total_return > 0,
        "train_sharpe_at_least_0_4": train_metrics.sharpe >= 0.4,
    }
    return {
        "strategy": "multi-asset ETF momentum rotation with defensive bond fallback",
        "execution": "signals use prior close only; rebalance at the next open; T+1 compatible; weights follow the selected weighting rule",
        "split_date": split_date.date().isoformat(),
        "cost_model": asdict(cost_model),
        "best_params": asdict(best_params),
        "train_metrics": asdict(train_metrics),
        "test_metrics": asdict(test_metrics),
        "equal_weight_buy_and_hold_benchmark": asdict(benchmark),
        "viability_checks": viability_checks,
        "viable": all(viability_checks.values()),
        "top_train_candidates": [
            {"score": score, "params": asdict(params), "metrics": asdict(metrics)}
            for score, params, metrics in candidates[:10]
        ],
    }


def run_pipeline(
    tdx_root: Path,
    output_dir: Path,
    initial_capital: float = 1_000_000.0,
    commission_rate: float = 0.00015,
    minimum_commission: float = 5.0,
    slippage_scenarios: tuple[float, ...] = (2.0, 5.0),
) -> dict[str, object]:
    frame, quality = load_tdx_universe(tdx_root)
    if not quality["usable"]:
        raise RuntimeError(f"data failed validation: {quality}")
    scenarios: dict[str, dict[str, object]] = {}
    for slippage_bps in slippage_scenarios:
        cost_model = ExecutionCostModel(
            initial_capital=initial_capital,
            commission_rate=commission_rate,
            minimum_commission=minimum_commission,
            slippage_bps=slippage_bps,
        )
        scenarios[f"single_side_{slippage_bps:g}_bps"] = optimize_and_validate(
            frame,
            cost_model,
        )
    result: dict[str, object] = {
        "assumptions": {
            "initial_capital": initial_capital,
            "commission_rate": commission_rate,
            "minimum_commission_per_order": minimum_commission,
            "single_side_slippage_bps_scenarios": list(slippage_scenarios),
        },
        "scenarios": scenarios,
        "all_scenarios_viable": all(scenario["viable"] for scenario in scenarios.values()),
        "data_quality": quality,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "etf_rotation_validation.json"
    output_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate a low-turnover ETF rotation strategy.")
    parser.add_argument("--tdx-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("data/rotation"))
    parser.add_argument("--initial-capital", type=float, default=1_000_000.0)
    parser.add_argument("--commission-rate", type=float, default=0.00015)
    parser.add_argument("--minimum-commission", type=float, default=5.0)
    parser.add_argument("--slippage-bps", type=float, nargs="+", default=(2.0, 5.0))
    args = parser.parse_args()
    print(
        json.dumps(
            run_pipeline(
                args.tdx_root,
                args.output_dir,
                initial_capital=args.initial_capital,
                commission_rate=args.commission_rate,
                minimum_commission=args.minimum_commission,
                slippage_scenarios=tuple(args.slippage_bps),
            ),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
