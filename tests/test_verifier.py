import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import verifier

TODAY = dt.date(2026, 12, 14)

class DeadlineDetectionTests(unittest.TestCase):
    def dates(self, text):
        return [d.isoformat() for d in verifier.deadline_dates(text, TODAY)]

    def test_phot_aubrac_application_period(self):
        self.assertEqual(self.dates('Les candidatures sont ouvertes du 15 octobre au 31 décembre'), ['2026-12-31'])

    def test_festival_dates_are_not_deadlines(self):
        self.assertEqual(self.dates('Le festival aura lieu du 17 au 25 septembre 2027'), [])

    def test_age_limit_is_not_a_deadline(self):
        self.assertEqual(self.dates('Appel à candidatures de jeunes photographes jusqu’à 16 ans'), [])

    def test_upy_entry_deadline(self):
        self.assertEqual(self.dates('UPY2027 Is now open for entries! The closing date is 4 January 2027, 23:59 hrs GMT.'), ['2027-01-04'])

    def test_raw_file_stage_is_not_deadline(self):
        self.assertEqual(self.dates('10 January 2027: RAW and hi-res files requested from shortlisted photographers'), [])

    def test_two_distinct_deadlines_are_kept(self):
        self.assertEqual(self.dates('Les dates limites de dépôt de dossier sont le 31 mars pour les exposants et le 31 mai pour les concours.'), ['2027-03-31', '2027-05-31'])

    def test_split_blocks_are_reassembled(self):
        html = '<p>Les candidatures sont ouvertes du 15 octobre</p><p>au 31 décembre 2026.</p>'
        _, lines, _ = verifier.parse_page(html)
        joined = ' '.join(lines)
        self.assertIn('2026-12-31', [d.isoformat() for d in verifier.deadline_dates(joined, TODAY)])

    def test_internal_application_link_is_found(self):
        html = '<a href="/candidature-exposant/">Candidature exposant</a><a href="/mentions-legales/">Mentions légales</a>'
        _, _, links = verifier.parse_page(html)
        self.assertEqual(verifier.candidate_links('https://example.org/', links), ['https://example.org/candidature-exposant/'])

if __name__ == '__main__':
    unittest.main()
