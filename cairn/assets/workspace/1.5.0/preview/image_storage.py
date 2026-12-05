"""Bounded local image files, serialized reservations and no replacement/eviction.

Constructing a Store writes nothing. Only an admitted owner save may publish.
Crash reservations/parts remain accounted for and are never resumed or removed.
"""
import platform_api as host
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import uuid
import zlib

EACH=5*1024*1024
TOTAL=10*1024*1024
CAP=100*1024*1024
SIDE=16384
PIXELS=40000000
BLOB=re.compile(r'[0-9a-f]{64}\.(png|jpg|webp)')
PART=re.compile(r'[0-9a-f]{32}\.part')
RECORD=re.compile(r'[0-9a-f]{32}\.(reserve|receipt)')


def need(ok,reason):
    if not ok:raise ValueError(reason)


def dimensions(raw,mime):
    need(type(raw) is bytes and 0<len(raw)<=EACH,'Use pictures up to 5 MiB each.')
    width=height=None
    if mime=='image/png':
        need(raw[:8]==b'\x89PNG\r\n\x1a\n','PNG signature does not match.')
        pos=8;seen=[]
        while pos<len(raw):
            need(len(seen)<4096 and pos+12<=len(raw),'Invalid PNG chunk framing.')
            n=int.from_bytes(raw[pos:pos+4],'big');kind=raw[pos+4:pos+8];end=pos+12+n
            need(end<=len(raw),'Truncated PNG chunk.')
            body=raw[pos+8:end-4]
            need(zlib.crc32(kind+body)==int.from_bytes(raw[end-4:end],'big'),'PNG checksum differs.')
            if not seen:
                need(kind==b'IHDR' and n==13,'PNG needs one initial header.')
                width,height,depth,color,compression,filtering,interlace=struct.unpack('>IIBBBBB',body)
                need(depth in {0:(1,2,4,8,16),2:(8,16),3:(1,2,4,8),4:(8,16),6:(8,16)}.get(color,())
                    and compression==filtering==0 and interlace in (0,1),'Unsupported PNG header.')
            else:need(kind!=b'IHDR','Repeated PNG header.')
            seen.append(kind);pos=end
            if kind==b'IEND':
                need(n==0 and pos==len(raw),'Invalid PNG ending.');break
        need(seen and seen[-1]==b'IEND' and b'IDAT' in seen,'Incomplete PNG image.')
    elif mime=='image/jpeg':
        need(raw.startswith(b'\xff\xd8\xff') and raw.endswith(b'\xff\xd9'),'JPEG signature does not match.')
        pos=2;segments=0;scan=False
        while pos<len(raw)-2:
            segments+=1;need(segments<=4096 and raw[pos]==255,'Invalid JPEG markers.')
            while pos<len(raw) and raw[pos]==255:pos+=1
            need(pos<len(raw),'Truncated JPEG marker.');marker=raw[pos];pos+=1
            if marker==0xda:
                need(width is not None and pos+3<=len(raw),'JPEG scan has no frame.')
                n=int.from_bytes(raw[pos:pos+2],'big')
                need(n==6+2*raw[pos+2] and raw[pos+2]>0 and pos+n<len(raw)-2,'Invalid JPEG scan.')
                scan=True;break  # Compressed scan; dimensions came from SOF.
            need(marker not in (0,0xd8,0xd9) and pos+2<=len(raw),'Invalid JPEG segment.')
            n=int.from_bytes(raw[pos:pos+2],'big');need(n>=2 and pos+n<=len(raw),'Truncated JPEG segment.')
            if marker in (0xc0,0xc1,0xc2):
                need(width is None and n>=8,'Ambiguous JPEG dimensions.')
                height=int.from_bytes(raw[pos+3:pos+5],'big');width=int.from_bytes(raw[pos+5:pos+7],'big')
                need(raw[pos+2] in (8,12) and n==8+3*raw[pos+7],'Invalid JPEG frame.')
            pos+=n
        need(scan,'JPEG has no image scan.')
    elif mime=='image/webp':
        need(len(raw)>=20 and raw[:4]==b'RIFF' and raw[8:12]==b'WEBP'
             and int.from_bytes(raw[4:8],'little')+8==len(raw),'WebP signature or length differs.')
        pos=12;image=None;extended=None;chunks=0
        while pos<len(raw):
            chunks+=1;need(chunks<=4096 and pos+8<=len(raw),'Invalid WebP chunk.')
            kind=raw[pos:pos+4];n=int.from_bytes(raw[pos+4:pos+8],'little');end=pos+8+n
            need(end+(n&1)<=len(raw) and kind not in (b'ANIM',b'ANMF'),'Unsupported or truncated WebP image.')
            body=raw[pos+8:end]
            if kind==b'VP8X':
                need(extended is None and pos==12 and n==10 and not body[0]&2,'Invalid WebP extended header.')
                extended=(int.from_bytes(body[4:7],'little')+1,int.from_bytes(body[7:10],'little')+1)
            if kind in (b'VP8 ',b'VP8L'):
                need(image is None,'Multiple WebP images are not supported.')
                if kind==b'VP8 ':
                    need(n>=10 and body[0]&1==0 and body[3:6]==b'\x9d\x01\x2a','Invalid WebP frame.')
                    image=(int.from_bytes(body[6:8],'little')&16383,int.from_bytes(body[8:10],'little')&16383)
                else:
                    need(n>=5 and body[0]==0x2f and body[4]&0xe0==0,'Invalid lossless WebP header.')
                    bits=int.from_bytes(body[1:5],'little');image=((bits&16383)+1,((bits>>14)&16383)+1)
            pos=end+(n&1)
        need(image is not None and (extended is None or extended==image),'WebP dimensions disagree.')
        width,height=image
    else:raise ValueError('Use PNG, JPEG or WebP pictures.')
    need(type(width) is int and type(height) is int and 0<width<=SIDE and 0<height<=SIDE
         and width*height<=PIXELS,'Picture dimensions exceed 16,384 pixels per side or 40 million pixels.')
    return width,height


def plain(path,absent=False):
    path=Path(path)
    need(path.is_absolute() and '..' not in path.parts,'An absolute plain image path is required.')
    for part in (path,*path.parents):
        try:info=part.lstat()
        except FileNotFoundError:
            if absent:continue
            raise
        need(not host.is_link(info),
             'Image paths cannot contain links or junctions.')
    return path


def read(path,limit):
    path=plain(path);before=path.stat()
    need(stat.S_ISREG(before.st_mode) and before.st_size<=limit,'Image file exceeds its read bound.')
    with path.open('rb') as stream:
        opened=os.fstat(stream.fileno());raw=stream.read(limit+1);after=os.fstat(stream.fileno())
    key=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns)
    need(len(raw)<=limit and key(before)==key(opened)==key(after)==key(plain(path).stat()),'Image file changed during inspection.')
    return raw


def record(raw):
    def pairs(items):
        result={}
        for k,v in items:
            need(k not in result,'Duplicate image reservation key.');result[k]=v
        return result
    value=json.loads(raw,object_pairs_hook=pairs)
    need(type(value) is dict and set(value)=={'schema','files'} and value['schema']=='ade-image-reservation/1'
         and type(value['files']) is list and 1<=len(value['files'])<=4,'Invalid image reservation.')
    seen=set()
    for entry in value['files']:
        need(type(entry) is dict and set(entry)=={'staged','filename','size'} and
            isinstance(entry['staged'],str) and PART.fullmatch(entry['staged']) and
            isinstance(entry['filename'],str) and BLOB.fullmatch(entry['filename']) and
            type(entry['size']) is int and 0<entry['size']<=EACH and entry['filename'] not in seen
            and entry['staged'] not in seen,
            'Invalid reserved image file.')
        seen.update((entry['filename'],entry['staged']))
    need(sum(e['size'] for e in value['files'])<=TOTAL,'Reserved images exceed one message.')
    return value


class Store:
    def __init__(self,root):self.root=plain(root,absent=True)

    def usage(self):
        plain(self.root,absent=True)
        if not self.root.exists():return {'bytes':0,'reserved_bytes':0,'limit':CAP}
        entries={};reservations=[]
        for index,path in enumerate(self.root.iterdir()):
            need(index<8192,'Image file count needs review before another save.')
            plain(path);info=path.stat()
            need(stat.S_ISREG(info.st_mode) and (BLOB.fullmatch(path.name) or PART.fullmatch(path.name)
                or RECORD.fullmatch(path.name) or path.name=='.upload.lock'),'Unexpected entry in image storage.')
            entries[path.name]=info.st_size
            if path.suffix=='.reserve':reservations.append(record(read(path,4096)))
        reserved=0
        for reservation in reservations:
            for entry in reservation['files']:
                held=max(entries.get(entry['staged'],0),entries.get(entry['filename'],0))
                reserved+=max(0,entry['size']-held)
        return {'bytes':sum(entries.values()),'reserved_bytes':reserved,'limit':CAP}

    @contextmanager
    def locked(self):
        host.require_supported()
        plain(self.root.parent);self.root.mkdir(exist_ok=True);plain(self.root)
        lock=plain(self.root/'.upload.lock',absent=True)
        with lock.open('a+b') as stream:
            if stream.tell()==0:stream.write(b'0');stream.flush();os.fsync(stream.fileno())
            stream.seek(0)
            try:host.lock_byte(stream)
            except OSError:raise ValueError('Another image save is in progress; your draft is retained.') from None
            try:yield
            finally:stream.seek(0);host.unlock_byte(stream)

    def image(self,item):
        name=item['filename'];need(isinstance(name,str) and BLOB.fullmatch(name),'Invalid image filename.')
        ext={'image/png':'png','image/jpeg':'jpg','image/webp':'webp'}.get(item['mime'])
        need(ext is not None and name==item['sha256']+'.'+ext and type(item['size']) is int
            and 0<item['size']<=EACH,'Stored image metadata changed.')
        raw=read(self.root/name,EACH)
        need(len(raw)==item['size'] and hashlib.sha256(raw).hexdigest()==item['sha256'],'Stored picture changed.')
        dimensions(raw,item['mime']);return raw

    def publish(self,images):
        need(type(images) is list and len(images)<=4 and sum(i['size'] for i in images)<=TOTAL,'Pictures exceed the 10 MiB total limit.')
        if not images:return
        with self.locked():
            unique={}
            for item in images:
                dimensions(item['raw'],item['mime'])
                ext={'image/png':'png','image/jpeg':'jpg','image/webp':'webp'}[item['mime']]
                need(item['size']==len(item['raw']) and item['sha256']==hashlib.sha256(item['raw']).hexdigest()
                    and item['filename']==item['sha256']+'.'+ext,'Image payload identity changed.')
                if plain(self.root/item['filename'],absent=True).exists():self.image(item)
                else:unique[item['filename']]=item
            if not unique:return
            entries=[{'staged':uuid.uuid4().hex+'.part','filename':name,'size':item['size']} for name,item in unique.items()]
            raw=json.dumps({'schema':'ade-image-reservation/1','files':entries},sort_keys=True,separators=(',',':')).encode()
            used=self.usage()
            need(used['bytes']+used['reserved_bytes']+len(raw)+sum(i['size'] for i in entries)<=CAP,
                'Local picture storage is full; your draft is retained. You can send text without pictures. No pictures were removed.')
            reservation=plain(self.root/(uuid.uuid4().hex+'.reserve'),absent=True)
            with reservation.open('xb') as stream:stream.write(raw);stream.flush();os.fsync(stream.fileno())
            for entry in entries:
                staged=plain(self.root/entry['staged'],absent=True);target=plain(self.root/entry['filename'],absent=True)
                need(staged.parent==target.parent==self.root,'Image publication left the approved directory.')
                with staged.open('xb') as stream:
                    stream.write(unique[entry['filename']]['raw']);stream.flush();os.fsync(stream.fileno())
                # Windows rename refuses an existing target, including a racer.
                # Never use replace; a failure retains its reservation and part.
                plain(staged);plain(target,absent=True);os.rename(staged,target)
                self.image(unique[entry['filename']])
            receipt=plain(reservation.with_suffix('.receipt'),absent=True)
            need(receipt.parent==reservation.parent==self.root,'Image receipt left the approved directory.')
            os.rename(reservation,receipt)
