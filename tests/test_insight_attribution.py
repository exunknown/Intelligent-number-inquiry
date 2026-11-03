import unittest
from decimal import Decimal as D

from app.services.insight_attribution import (
    calculate_additive_attribution,
    calculate_structure_contribution,
    select_expansion_members,
    supports_additive_attribution,
)


class InsightAttributionTest(unittest.TestCase):
    def test_change_and_structure_contribution(self):
        result = calculate_additive_attribution(
            current={"华东": D("80"), "华北": D("20")},
            baseline={"华东": D("100"), "华北": D("20")},
            parent_current=D("100"),
            parent_baseline=D("120"),
            current_complete=True,
            baseline_complete=True,
        )

        east = next(row for row in result.rows if row.member == "华东")
        self.assertEqual(D("-20"), east.change)
        self.assertEqual(D("0.8"), east.structure_share)
        self.assertEqual(D("1"), east.net_change_share)
        self.assertTrue(result.reconciled)

    def test_net_zero_suppresses_contribution_ratio(self):
        result = calculate_additive_attribution(
            current={"A": D("120"), "B": D("80")},
            baseline={"A": D("80"), "B": D("120")},
            parent_current=D("200"),
            parent_baseline=D("200"),
        )

        self.assertTrue(all(row.net_change_share is None for row in result.rows))
        self.assertIn("总量基本持平", result.warnings[0])

    def test_new_lost_and_missing_are_not_collapsed(self):
        zero_policy = calculate_additive_attribution(
            current={"NEW": D("5")},
            baseline={"LOST": D("8")},
            parent_current=D("5"),
            parent_baseline=D("8"),
            empty_member_policy="zero",
            current_complete=True,
            baseline_complete=True,
        )
        self.assertEqual(
            {"NEW": "new", "LOST": "lost"},
            {row.member: row.status for row in zero_policy.rows},
        )
        self.assertTrue(zero_policy.reconciled)

        missing = calculate_additive_attribution(
            current={"A": D("5")},
            baseline={},
            parent_current=D("5"),
            parent_baseline=D("0"),
            empty_member_policy="missing",
        )
        self.assertFalse(missing.reconciled)
        self.assertTrue(all(row.status == "missing" for row in missing.rows))
        self.assertTrue(all(row.change is None for row in missing.rows))

    def test_reconciliation_includes_unmapped_and_uses_epsilon(self):
        result = calculate_additive_attribution(
            current={"A": D("80")},
            baseline={"A": D("100")},
            parent_current=D("100.0000005"),
            parent_baseline=D("120"),
            unmapped_current=D("20"),
            unmapped_baseline=D("20"),
            current_complete=True,
            baseline_complete=True,
        )

        self.assertTrue(result.reconciled)

        unreconciled = calculate_additive_attribution(
            current={"A": D("80")},
            baseline={"A": D("100")},
            parent_current=D("101"),
            parent_baseline=D("120"),
            unmapped_current=D("20"),
            unmapped_baseline=D("20"),
            current_complete=True,
            baseline_complete=True,
        )
        self.assertFalse(unreconciled.reconciled)
        self.assertIn("部分证据", unreconciled.warnings[-1])

    def test_baseline_zero_and_negative_values_follow_display_rules(self):
        baseline_zero = calculate_additive_attribution(
            current={"A": D("5")},
            baseline={"A": D("0")},
            parent_current=D("5"),
            parent_baseline=D("0"),
        )
        self.assertEqual(D("1"), baseline_zero.rows[0].net_change_share)

        negative = calculate_additive_attribution(
            current={"A": D("-10"), "B": D("20")},
            baseline={"A": D("-10"), "B": D("20")},
            parent_current=D("10"),
            parent_baseline=D("10"),
        )
        self.assertTrue(all(row.structure_share is None for row in negative.rows))

    def test_non_additive_metric_is_rejected(self):
        self.assertFalse(supports_additive_attribution("count_distinct"))
        self.assertFalse(supports_additive_attribution("number"))
        self.assertTrue(supports_additive_attribution("sum"))
        self.assertTrue(supports_additive_attribution("count"))

    def test_expansion_uses_largest_absolute_change_only_when_reconciled(self):
        result = calculate_additive_attribution(
            current={"A": D("70"), "B": D("30")},
            baseline={"A": D("100"), "B": D("10")},
            parent_current=D("100"),
            parent_baseline=D("110"),
            current_complete=True,
            baseline_complete=True,
        )

        self.assertEqual(("A",), select_expansion_members(result))
        self.assertEqual(("A", "B"), select_expansion_members(result, limit=2))
        self.assertEqual((), select_expansion_members(result, limit=0))

        unreconciled = calculate_additive_attribution(
            current={"A": D("70")},
            baseline={"A": D("100")},
            parent_current=D("999"),
            parent_baseline=D("110"),
            current_complete=True,
            baseline_complete=True,
        )
        self.assertEqual((), select_expansion_members(unreconciled))

    def test_complete_periods_allow_single_sided_zero_fill(self):
        result = calculate_additive_attribution(
            current={"NEW": D("5")},
            baseline={"LOST": D("8")},
            parent_current=D("5"),
            parent_baseline=D("8"),
            empty_member_policy="missing",
            current_complete=True,
            baseline_complete=True,
        )

        self.assertEqual(
            {"NEW": "new", "LOST": "lost"},
            {row.member: row.status for row in result.rows},
        )
        new_row = next(row for row in result.rows if row.member == "NEW")
        self.assertEqual(D("0"), new_row.baseline)
        self.assertEqual(D("5"), new_row.change)
        self.assertTrue(result.current_reconciled)
        self.assertTrue(result.baseline_reconciled)
        self.assertTrue(result.reconciled)

    def test_incomplete_period_never_turns_missing_into_zero(self):
        result = calculate_additive_attribution(
            current={"A": D("5")},
            baseline={},
            parent_current=D("5"),
            parent_baseline=D("0"),
            current_complete=True,
            baseline_complete=False,
        )

        self.assertFalse(result.reconciled)
        self.assertFalse(result.current_reconciled)
        self.assertFalse(result.baseline_reconciled)
        self.assertTrue(all(row.status == "missing" for row in result.rows))
        self.assertTrue(all(row.change is None for row in result.rows))
        self.assertIn("不完整", result.warnings[0])

    def test_reconciled_flags_are_tracked_per_period(self):
        result = calculate_additive_attribution(
            current={"A": D("80"), "B": D("20")},
            baseline={"A": D("50")},
            parent_current=D("100"),
            parent_baseline=D("80"),
            empty_member_policy="zero",
            current_complete=True,
            baseline_complete=True,
        )

        self.assertTrue(result.current_reconciled)
        self.assertFalse(result.baseline_reconciled)
        self.assertFalse(result.reconciled)

    def test_structure_uses_only_current_period(self):
        result = calculate_structure_contribution(
            current={"A": D("80"), "B": D("20")},
            parent_current=D("100"),
            complete=True,
        )

        self.assertTrue(result.current_reconciled)
        self.assertEqual(D("0.8"), result.rows[0].structure_share)
        self.assertTrue(all(row.baseline is None for row in result.rows))
        self.assertTrue(all(row.change is None for row in result.rows))
        self.assertTrue(all(row.status == "present" for row in result.rows))
        self.assertEqual((), result.warnings)

    def test_structure_incomplete_period_hides_share(self):
        result = calculate_structure_contribution(
            current={"A": D("80"), "B": D("20")},
            parent_current=D("100"),
            complete=False,
        )

        self.assertFalse(result.current_reconciled)
        self.assertTrue(all(row.structure_share is None for row in result.rows))
        self.assertIn("不完整", result.warnings[0])

    def test_structure_hides_share_for_negative_participants(self):
        negative_member = calculate_structure_contribution(
            current={"A": D("120"), "B": D("-20")},
            parent_current=D("100"),
            complete=True,
        )
        self.assertTrue(
            all(row.structure_share is None for row in negative_member.rows)
        )

        negative_unmapped = calculate_structure_contribution(
            current={"A": D("100")},
            parent_current=D("90"),
            unmapped_current=D("-10"),
            complete=True,
        )
        self.assertTrue(
            all(row.structure_share is None for row in negative_unmapped.rows)
        )

        zero_parent = calculate_structure_contribution(
            current={"A": D("0")},
            parent_current=D("0"),
            complete=True,
        )
        self.assertTrue(all(row.structure_share is None for row in zero_parent.rows))


if __name__ == "__main__":
    unittest.main()
