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

    def test_festival_range_is_separate_from_deadline(self):
        got = verifier.festival_dates('Le festival aura lieu du 17 au 25 septembre 2027.', TODAY)
        self.assertEqual([d.isoformat() for d in got], ['2027-09-17', '2027-09-25'])

    def test_festival_date_not_misread_as_application_deadline(self):
        self.assertEqual(self.dates('Le festival aura lieu du 17 au 25 septembre 2027.'), [])

    def test_http_and_private_hosts_rejected(self):
        with self.assertRaises(ValueError):
            verifier.validate_public_https('http://example.org')
        with self.assertRaises(ValueError):
            verifier.validate_public_https('https://127.0.0.1')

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


    def test_post_selection_original_files_are_not_deadline(self):
        self.assertEqual(self.dates('Avant le 25 janvier : Les photographes présélectionnés doivent nous envoyer leurs fichiers originaux.'), [])

    def test_portfolio_review_sent_after_submission_is_not_deadline(self):
        self.assertEqual(self.dates('Un commentaire écrit sur votre envoi, envoyé le lundi 11 janvier 2027. Les frais se règlent au dépôt, avant la clôture.'), [])

    def test_memorial_classification_date_is_not_deadline(self):
        self.assertEqual(self.dates('01/12/2026: Closing of the period to send photographs and videos to the competition. 05/12/2026: Classification of received photographs and videos begins.'), ['2026-12-01'])

    def test_upy_raw_deadline_is_not_entry_deadline(self):
        self.assertEqual(self.dates('15 January 2027: RAW and hi-res file deadline'), [])


    def test_internal_links_prioritize_current_application_pages(self):
        html = ('<a href="/contact/">Contact</a>'
                '<a href="/festival-2025/">Archives 2025</a>'
                '<a href="/candidature-2027/">Candidature 2027</a>'
                '<a href="/reglement-2027/">Règlement 2027</a>')
        _, _, links = verifier.parse_page(html)
        self.assertEqual(verifier.candidate_links('https://example.org/', links, current_year=2026),
                         ['https://example.org/candidature-2027/', 'https://example.org/reglement-2027/'])

    def test_internal_application_link_is_found(self):
        html = '<a href="/candidature-exposant/">Candidature exposant</a><a href="/mentions-legales/">Mentions légales</a>'
        _, _, links = verifier.parse_page(html)
        self.assertEqual(verifier.candidate_links('https://example.org/', links), ['https://example.org/candidature-exposant/'])

if __name__ == '__main__':
    unittest.main()
