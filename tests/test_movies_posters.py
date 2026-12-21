import unittest
import movies_posters as p
class PosterTests(unittest.TestCase):
 def test_exact_year_and_title(self):
  a={'title':'Example Movie','year':'2018','type':'movie'};b={'title':'Example Movie','year':'2025','type':'movie'}
  self.assertEqual(p.choose([a,b],'Example.Movie.2025.1080p', 'movie'),b)
  self.assertIsNone(p.choose([a,b],'Example.Movie.1080p','movie'))
  self.assertIsNone(p.choose([a],'Example.Movie.Sequel.2018.1080p','movie'))
  self.assertIsNone(p.choose([a],'Example.Movie.2018.1080p','series'))
 def test_series(self):
  a={'title':'Example Series','year':'2020','type':'series'}
  self.assertEqual(p.choose([a],'Example.Series.S01E02.1080p','series'),a)
if __name__=='__main__':unittest.main()
