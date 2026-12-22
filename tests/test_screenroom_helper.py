import errno,hashlib,json,os,subprocess,tempfile,time,pathlib,unittest,sys,threading
from collections import namedtuple
from unittest.mock import patch
sys.path.insert(0,os.getcwd())
import screenroom_helper as h
class HelperTest(unittest.TestCase):
 def setUp(self):
  self.t=tempfile.TemporaryDirectory();r=pathlib.Path(self.t.name);self.media=r/'media';self.state=r/'state';self.staging=r/'staging'
  for p in (self.media,self.state,self.staging,self.staging/'.screenroom-completed',self.media/'movies',self.media/'series'):p.mkdir()
  with patch.object(h.Helper,'watch',return_value=None):self.helper=h.Helper(self.media,self.state,self.staging)
  self.source=self.media/'movies'/'Test.mp4'
  subprocess.run(['/usr/bin/ffmpeg','-hide_banner','-loglevel','error','-f','lavfi','-i','testsrc2=size=320x180:rate=25','-t','3','-c:v','libx264','-qp','0','-pix_fmt','yuv420p',str(self.source)],check=True)
 def tearDown(self):self.t.cleanup()
 def test_compression(self):
  id='local-'+hashlib.sha256(str(self.source.relative_to(self.media)).encode()).hexdigest()[:32];usage=namedtuple('Usage','total used free')(100*h.GIB,0,99*h.GIB)
  with patch.object(h.shutil,'disk_usage',return_value=usage):
   self.helper.start(id)
   deadline=time.time()+30
   while self.helper.status()['status'] in ('checking','encoding') and time.time()<deadline:time.sleep(.2)
  job=self.helper.status();self.assertEqual(job['status'],'complete',job);self.assertTrue(self.source.exists());self.assertLess(job['after'],job['before'])
  out=self.source.with_name('Test [HEVC].mkv');self.assertTrue(out.exists());self.assertEqual(self.helper.probe(out)['codec'],'hevc')
 def test_tracked_import(self):
  folder=self.staging/'Synthetic release';folder.mkdir();video=folder/'Synthetic.mp4';video.write_bytes(self.source.read_bytes());(folder/'evil.exe').write_text('not media');(folder/'sample.mp4').write_bytes(self.source.read_bytes());
  key='SABnzbd_nzo_test';self.helper.track([key],'movie');marker=self.staging/'.screenroom-completed'/(key+'.json');marker.write_text(json.dumps({'ok':True,'folder':folder.name,'files':['Synthetic.mp4','evil.exe','sample.mp4']}));os.utime(marker,(time.time()-10,time.time()-10))
  with patch.object(h.shutil,'which',return_value=None):self.helper.check_imports()
  out=self.media/'movies'/'Synthetic release'/'Synthetic.mp4';self.assertTrue(out.exists());self.assertFalse(video.exists());self.assertTrue((folder/'evil.exe').exists());self.assertTrue((folder/'sample.mp4').exists());self.assertEqual(self.helper.import_status()[0]['status'],'imported')
 def test_uuid_completion_script_and_import(self):
  import runpy
  module=runpy.run_path('screenroom-complete.py')
  folder=self.staging/'UUID release';folder.mkdir();video=folder/'Synthetic.mp4';video.write_bytes(self.source.read_bytes())
  key='12345678-1234-4abc-8def-123456789abc'
  with patch.dict(os.environ,{'SAB_NZO_ID':key,'SAB_COMPLETE_DIR':str(folder),'SAB_PP_STATUS':'0','SAB_STATUS':'completed','SAB_FILES':'["Synthetic.mp4"]'},clear=True):
   module['main'](self.staging)
  marker=self.staging/'.screenroom-completed'/(key+'.json')
  self.assertTrue(marker.exists());self.assertTrue(json.loads(marker.read_text())['ok'])
  with self.assertRaises(h.Refused):self.helper.track(['../bad'],'movie')
  self.helper.track([key],'movie');os.utime(marker,(time.time()-10,time.time()-10))
  with patch.object(h.shutil,'which',return_value=None):self.helper.check_imports()
  self.assertTrue((self.media/'movies'/'UUID release'/'Synthetic.mp4').exists());self.assertEqual(self.helper.import_status()[0]['status'],'imported')
 def test_cross_mount_import(self):
  folder=self.staging/'Local test';folder.mkdir();src=folder/'Test.mp4';original=self.source.read_bytes();src.write_bytes(original)
  real_link=os.link
  def cross_mount(source,target,**kw):
   if pathlib.Path(source)==src:raise OSError(errno.EXDEV,'Invalid cross-device link')
   return real_link(source,target,**kw)
  usage=namedtuple('Usage','total used free')(100*h.GIB,0,99*h.GIB)
  with patch.object(h.shutil,'which',return_value=None),patch.object(h.shutil,'disk_usage',return_value=usage),patch.object(h.os,'link',side_effect=cross_mount):
   self.helper.import_job({'ok':True,'folder':folder.name},'movie')
  out=self.media/'movies'/'Local test'/'Test.mp4';self.assertEqual(out.read_bytes(),original);self.assertFalse(src.exists());self.assertEqual(list(out.parent.glob('.screenroom-copy-*')),[])
 def test_cross_mount_low_space_preserves_source(self):
  folder=self.staging/'Low space test';folder.mkdir();src=folder/'Test.mp4';original=self.source.read_bytes();src.write_bytes(original)
  usage=namedtuple('Usage','total used free')(100*h.GIB,100*h.GIB,0)
  with patch.object(h.shutil,'which',return_value=None),patch.object(h.shutil,'disk_usage',return_value=usage),patch.object(h.os,'link',side_effect=OSError(errno.EXDEV,'Invalid cross-device link')):
   with self.assertRaises(h.Refused):self.helper.import_job({'ok':True,'folder':folder.name},'movie')
  out=self.media/'movies'/'Low space test'/'Test.mp4';self.assertFalse(out.exists());self.assertEqual(src.read_bytes(),original)
 def test_cross_mount_publication_failure_preserves_source(self):
  folder=self.staging/'Failure test';folder.mkdir();src=folder/'Test.mp4';original=self.source.read_bytes();src.write_bytes(original)
  def failed_link(source,target,**kw):
   if pathlib.Path(source)==src:raise OSError(errno.EXDEV,'Invalid cross-device link')
   raise FileExistsError(errno.EEXIST,'Destination exists')
  usage=namedtuple('Usage','total used free')(100*h.GIB,0,99*h.GIB)
  with patch.object(h.shutil,'which',return_value=None),patch.object(h.shutil,'disk_usage',return_value=usage),patch.object(h.os,'link',side_effect=failed_link):
   with self.assertRaises(FileExistsError):self.helper.import_job({'ok':True,'folder':folder.name},'movie')
  out=self.media/'movies'/'Failure test'/'Test.mp4';self.assertFalse(out.exists());self.assertEqual(src.read_bytes(),original);self.assertEqual(list(out.parent.glob('.screenroom-copy-*')),[])
 def test_only_tracked(self):
  folder=self.staging/'Untracked';folder.mkdir();v=folder/'video.mp4';v.write_bytes(self.source.read_bytes());m=self.staging/'.screenroom-completed'/'SABnzbd_nzo_untracked.json';m.write_text(json.dumps({'ok':True,'folder':folder.name}));os.utime(m,(time.time()-10,time.time()-10));self.helper.check_imports();self.assertTrue(v.exists())
 def test_local_inspect_and_frame(self):
  import base64
  id='local-'+hashlib.sha256(str(self.source.relative_to(self.media)).encode()).hexdigest()[:32]
  self.assertEqual(self.helper.inspect(id)['width'],320)
  data=base64.b64decode(self.helper.preview(id)['jpeg']);self.assertTrue(data.startswith(b'\xff\xd8\xff'));self.assertLess(len(data),80*1024)
  with self.assertRaises(h.Refused):self.helper.inspect('../not-media')
 def test_delete_only_selected_video(self):
  another=self.media/'movies'/'Other.mp4';another.write_bytes(self.source.read_bytes());id='local-'+hashlib.sha256(str(self.source.relative_to(self.media)).encode()).hexdigest()[:32]
  self.helper.job={'id':id,'status':'encoding'}
  with self.assertRaises(h.Refused):self.helper.delete(id)
  self.assertTrue(self.source.exists())
  self.helper.job=None
  self.assertTrue(self.helper.delete(id)['deleted']);self.assertFalse(self.source.exists());self.assertTrue(another.exists())
  with self.assertRaises(h.Refused):self.helper.delete(id)
  with self.assertRaises(h.Refused):self.helper.delete('../Other.mp4')
  alias=self.media/'movies'/'Alias.mp4';alias.symlink_to(another);aid='local-'+hashlib.sha256(str(alias.relative_to(self.media)).encode()).hexdigest()[:32]
  with self.assertRaises(h.Refused):self.helper.delete(aid)
  self.assertTrue(another.exists())
 def test_link_rejection(self):
  folder=self.staging/'Bad';folder.mkdir();(folder/'video.mp4').symlink_to(self.source)
  with self.assertRaises(h.Refused):self.helper.import_job({'ok':True,'folder':folder.name},'movie')
if __name__=='__main__':unittest.main(verbosity=2)
