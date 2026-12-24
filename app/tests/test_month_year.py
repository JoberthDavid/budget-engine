from datetime import date, datetime

from django.test import SimpleTestCase

from app.month_year import month_year


class MonthYearTests(SimpleTestCase):
    def test_formatos(self):
        self.assertEqual(month_year(date(2017, 1, 1)), "jan/2017")
        self.assertEqual(month_year(datetime(2023, 12, 5, 10, 0)), "dez/2023")
        self.assertEqual(month_year("2023-07-01"), "jul/2023")
        self.assertEqual(month_year("2023-07"), "jul/2023")
        self.assertEqual(month_year(""), "")
        self.assertEqual(month_year(None), "")
        self.assertEqual(month_year("jul/2023"), "jul/2023")
