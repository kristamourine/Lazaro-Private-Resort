"""Offline regression checks; no guest data or database required."""
import pathlib, re, unittest
import identity_ocr
ROOT=pathlib.Path(__file__).parent
class LayoutTests(unittest.TestCase):
    def test_regions_inside_card(self):
        js=(ROOT/'static/identity.js').read_text()
        raw=re.search(r'var digitalLayout = \{(.*?)\};',js).group(1)
        regions={k:list(map(float,v.split(','))) for k,v in re.findall(r'(\w+):\[([^]]+)\]',raw)}
        self.assertEqual(set(regions),{'last_name','given_name','middle_name','dob','address','id_number'})
        for x,y,w,h in regions.values():
            self.assertTrue(0<=x<x+w<=1 and 0<=y<y+h<=1)
    def test_version_matches(self):
        for path in ('config.py','static/identity.js'):
            self.assertIn('hybrid-reader-v30-adaptive',(ROOT/path).read_text())
    def test_strict_number_validation(self):
        f=identity_ocr.clean_field_crop;self.assertEqual(f('id_number','1234567890123456','Philippine National ID'),'1234-5678-9012-3456');self.assertEqual(f('id_number','A123','Philippine National ID'),'');self.assertEqual(f('id_number','A123','Passport'),'')
if __name__=='__main__': unittest.main()
