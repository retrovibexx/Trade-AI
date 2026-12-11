import unittest

from backtest_engine import run_ym_backtest


class BacktestEngineTests(unittest.TestCase):
    def make_bars(self, count=80):
        bars = []
        price = 40000.0
        for i in range(count):
            bars.append({
                "time": 1790000000 + i * 300,
                "open": price,
                "high": price + 3,
                "low": price - 3,
                "close": price + (0.5 if i % 2 == 0 else -0.5),
            })
        return bars

    def test_requires_enough_completed_candles(self):
        result = run_ym_backtest(self.make_bars(20))
        self.assertEqual(result["status"], "INSUFFICIENT_DATA")

    def test_no_signal_returns_zero_trades_and_simulation_only(self):
        result = run_ym_backtest(self.make_bars())
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["trades_count"], 0)
        self.assertEqual(result["net_pnl"], 0)
        self.assertFalse(result.get("execution_enabled", False))
        self.assertEqual(result["mode"], "HISTORICAL_SIMULATION_ONLY")

    def test_stop_first_assumption_is_documented(self):
        result = run_ym_backtest(self.make_bars())
        self.assertIn("Stop assumed first", result["assumptions"]["same_bar_stop_and_target"])


if __name__ == "__main__":
    unittest.main()
