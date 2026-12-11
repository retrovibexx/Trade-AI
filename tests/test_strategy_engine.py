import unittest

from strategy_engine import (
    CombineConfig,
    check_combine_guard,
    size_ym_position,
)


class RiskEngineTests(unittest.TestCase):
    def test_ym_contract_sizing_respects_dollar_risk(self):
        result = size_ym_position(entry=40000, stop=39985, risk_budget=75, max_contracts=1)
        self.assertEqual(result["contracts"], 1)
        self.assertEqual(result["estimated_risk"], 75.0)

    def test_ym_contract_rejected_when_stop_exceeds_budget(self):
        result = size_ym_position(entry=40000, stop=39980, risk_budget=75, max_contracts=1)
        self.assertEqual(result["contracts"], 0)

    def test_guard_fails_closed_without_live_account_state(self):
        result = check_combine_guard({})
        self.assertFalse(result["allowed"])

    def test_guard_blocks_after_daily_loss_limit(self):
        state = {
            "account_balance": 50000, "max_loss_floor": 48000, "unrealized_pnl": 0,
            "realized_day_pnl": -200, "trades_today": 1, "consecutive_losses": 1,
            "best_day_profit": 0, "total_profit": 0, "open_positions": 0,
            "pending_orders": 0, "clock_ct_hour": 10, "clock_ct_minute": 0,
        }
        self.assertFalse(check_combine_guard(state)["allowed"])

    def test_guard_blocks_duplicate_or_overtrading(self):
        state = {
            "account_balance": 50000, "max_loss_floor": 48000, "unrealized_pnl": 0,
            "realized_day_pnl": 0, "trades_today": 3, "consecutive_losses": 0,
            "best_day_profit": 0, "total_profit": 0, "open_positions": 0,
            "pending_orders": 0, "clock_ct_hour": 10, "clock_ct_minute": 0,
        }
        self.assertFalse(check_combine_guard(state)["allowed"])


if __name__ == "__main__":
    unittest.main()
