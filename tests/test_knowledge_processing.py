import unittest
from app.knowledge.processing import clean_text


class CleaningTests(unittest.TestCase):
    def test_preserves_standalone_quantities_and_scientific_notation(self):
        self.assertEqual(clean_text('Dose:\n18\nWater:\n300\n1e3\n0.5'), 'Dose:\n18\nWater:\n300\n1e3\n0.5')

    def test_removes_only_cue_indices_immediately_before_timestamps(self):
        self.assertEqual(clean_text('1\n00:00:01.000 --> 00:00:03.000\nUse 18 g\n\n300'), 'Use 18 g\n\n300')
