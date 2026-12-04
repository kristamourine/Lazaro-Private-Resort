import ast, re, json, unittest
from datetime import date, datetime, timedelta
from pathlib import Path
import identity_ocr
ns = vars(identity_ocr)
class Tests(unittest.TestCase):
 def test_qr_only(self):
  q=json.dumps({'subject':{'fName':'JUAN','lName':'DELA CRUZ','DOB':'2000-01-15','PCN':'1234567890123456'}})
  f,s,c=ns['consensus_identity_fields']([], 'Philippine National ID',q)
  self.assertEqual(f['full_name'],'JUAN DELA CRUZ'); self.assertEqual(f['id_number'],'1234-5678-9012-3456'); self.assertEqual(f['dob'],'2000-01-15')
 def test_no_qr(self):
  f,s,c=ns['consensus_identity_fields']([], 'UMID','https://example.com'); self.assertFalse(any(f.values()))
 def test_psn_not_pcn(self):
  f=ns['structured_fields']('Philippine National ID',json.dumps({'idNumber':'1234567890123456'})); self.assertEqual(f['id_number'],'')
 def test_mrz_bad(self):
  self.assertEqual(ns['checked_mrz']('P<PHL'+ 'A'*39+'\n'+'0'*43+'1'),{})
if __name__=='__main__': unittest.main()
