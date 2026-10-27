"""Tests for the deployment-time parameters of SRS Table 6."""

import unittest

from ec.config import Config, ConfigurationError
from ec.signals import OperatingMode


class TestConfig(unittest.TestCase):

    def test_baseline_is_valid(self):
        Config().validate()  # must not raise

    def test_baseline_matches_table_6(self):
        c = Config()
        self.assertEqual(c.FLOORS_COUNT, 25)          # N-CON-01
        self.assertEqual(c.ELEVATORS_COUNT, 5)        # N-CON-01
        self.assertEqual(c.BOTTOM_FLOOR, 0)           # B1, N-CON-02
        self.assertEqual(c.TOP_FLOOR, 24)             # N-CON-02
        self.assertEqual(c.MAXIMUM_WEIGHT, 1000.0)    # N-CON-03
        self.assertEqual(c.MAXIMUM_PASSENGERS, 12)    # N-CON-03
        self.assertEqual(c.PERIOD_TIME, 5.0)          # F-DR-01
        self.assertEqual(c.DOOR_MINIMUM_OPEN_TIME, 3.0)   # F-DR-05
        self.assertEqual(c.OBSTRUCTION_TIME_LIMIT, 20.0)  # F-DR-07
        self.assertEqual(c.FIRE_RECALL_FLOOR, 1)      # DEC-15
        self.assertEqual(c.BACKUP_CAB_LIMIT, 1)       # DEC-16
        self.assertEqual(c.EVENT_RESPONSE_TIME, 0.2)  # DEC-14
        self.assertEqual(c.PUBLIC_FLOORS, (0, 1))     # DEC-07
        self.assertIs(c.DEFAULT_MODE, OperatingMode.AUTO)  # F-MOD-01

    def test_full_load_threshold_is_800_kg(self):
        """3.2.2.1: Full = 80 % of MAXIMUM WEIGHT at baseline."""
        self.assertEqual(Config().FULL_LOAD_THRESHOLD, 800.0)

    def test_building_has_25_floors_b1_to_24(self):
        floors = Config().ALL_FLOORS
        self.assertEqual(len(floors), 25)
        self.assertEqual(floors[0], 0)
        self.assertEqual(floors[-1], 24)

    def test_period_time_out_of_range_is_configuration_error(self):
        """F-SYS-01 acceptance: PERIOD TIME = 30 s must stop Turn ON."""
        with self.assertRaises(ConfigurationError) as ctx:
            Config.load({"PERIOD_TIME": 30.0})
        self.assertIn("CONFIGURATION ERROR", str(ctx.exception))
        self.assertIn("PERIOD_TIME", str(ctx.exception))

    def test_period_time_in_range_is_accepted(self):
        self.assertEqual(Config.load({"PERIOD_TIME": 12.0}).PERIOD_TIME, 12.0)

    def test_unknown_parameter_is_rejected(self):
        with self.assertRaises(ConfigurationError):
            Config.load({"PERIOD_TIME_XYZ": 5.0})

    def test_floor_count_must_match_floor_range(self):
        with self.assertRaises(ConfigurationError):
            Config.load({"FLOORS_COUNT": 30})

    def test_fire_recall_floor_must_exist(self):
        with self.assertRaises(ConfigurationError):
            Config.load({"FIRE_RECALL_FLOOR": 99})

    def test_obstruction_limit_below_20_seconds_is_rejected(self):
        """DEC-08 / F-DR-07: valid range is 20-60 s."""
        with self.assertRaises(ConfigurationError):
            Config.load({"OBSTRUCTION_TIME_LIMIT": 10.0})

    def test_event_response_time_above_half_a_second_is_rejected(self):
        """Table 6: EVENT RESPONSE TIME must stay <= 0.5 s."""
        with self.assertRaises(ConfigurationError):
            Config.load({"EVENT_RESPONSE_TIME": 1.0})


if __name__ == "__main__":
    unittest.main()
