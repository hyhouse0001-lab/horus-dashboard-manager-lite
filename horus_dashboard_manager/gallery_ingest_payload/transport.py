"""Bounded, owner-scoped transfer; no network fetching or arbitrary paths."""
import base64,hashlib,re,time
MAX_BYTES=12_000_000
CHUNK_BYTES=96_000
TTL=900
class TransferError(ValueError): pass
class Transfer:
    def __init__(self,clock=time.monotonic):
        self.clock=clock
        self.session=None
    def expire(self):
        if self.session and self.clock()-self.session["touched"]>TTL:
            self.session=None
            return True
        return False
    def current(self,owner,sha):
        self.expire()
        s=self.session
        if s is None or (s["owner"],s["sha"])!=(owner,sha):
            raise TransferError("No matching active transfer")
        return s
    def begin(self,owner,sha,size):
        self.expire()
        if not owner or not isinstance(sha,str) or not re.fullmatch(r"[a-f0-9]{64}",sha) or type(size) is not int or not 1<=size<=MAX_BYTES:
            raise TransferError("Invalid manifest")
        if self.session:
            s=self.current(owner,sha)
            if s["size"]!=size: raise TransferError("Size differs")
        else:
            s=self.session={"owner":owner,"sha":sha,"size":size,"parts":[],"length":0}
        s["touched"]=self.clock()
        return len(s["parts"])
    def append(self,owner,sha,index,payload):
        s=self.current(owner,sha)
        if type(index) is not int or not 0<=index<125 or not isinstance(payload,str) or not 1<=len(payload)<=128000:
            raise TransferError("Invalid chunk")
        raw=base64.b64decode(payload,validate=True)
        parts=s["parts"]
        if index<len(parts):
            if parts[index]!=raw: raise TransferError("Conflicting retry")
        else:
            if index!=len(parts) or not 1<=len(raw)==min(CHUNK_BYTES,s["size"]-s["length"]):
                raise TransferError("Wrong chunk length or order")
            parts.append(raw)
            s["length"]+=len(raw)
        s["touched"]=self.clock()
        return len(parts)
    def commit(self,owner,sha):
        s=self.current(owner,sha)
        if s["length"]!=s["size"]: raise TransferError("Transfer incomplete")
        raw=b"".join(s["parts"])
        if hashlib.sha256(raw).hexdigest()!=sha: raise TransferError("Checksum mismatch")
        return raw
    def clear(self,owner,sha):
        self.current(owner,sha)
        self.session=None
