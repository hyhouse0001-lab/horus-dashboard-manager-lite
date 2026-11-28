import unittest
from run import configuration
from enroll import GATEWAY

class RelayTests(unittest.TestCase):
    def setUp(self):
        self.options = dict(relay_ip="192.168.1.10",camera_ip="192.168.1.11",
            baby_uid="example",rtsp_password="x"*24,previous_preload_disabled=True)
    def test_exact_source(self):
        _,_,_,cfg = configuration(self.options)
        self.assertEqual(cfg["streams"]["nanit"],"ffmpeg:rtmp://127.0.0.1:1935/local/example")
        self.assertEqual(cfg["api"]["listen"],"127.0.0.1:1984")
        self.assertEqual(cfg["webrtc"]["listen"],"")
    def test_invalid(self):
        for k,v in [("relay_ip","8.8.8.8"),("camera_ip","127.0.0.1"),
                    ("camera_ip","192.168.1.10"),("baby_uid","../x"),
                    ("rtsp_password","short"),("previous_preload_disabled",False)]:
            with self.subTest(k=k,v=v), self.assertRaises(ValueError):
                configuration(dict(self.options,**{k:v}))
    def test_gateway(self):
        self.assertEqual(GATEWAY,"172.30.32.2")

if __name__=="__main__":
    unittest.main()
