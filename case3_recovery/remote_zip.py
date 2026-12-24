"""Seekable HTTPS Range reader for large GitHub artifact ZIPs.

Selected members are checked by ZIP CRC; source archives additionally by SHA256.
The full artifact digest is recorded but cannot be verified without a full download.
"""
import collections
import io
import os
import re
import time
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None


def download_url(repository, artifact_id):
    token = os.environ.get('GH_TOKEN') or os.environ.get('GITHUB_TOKEN')
    if not token: raise RuntimeError('HTTP Range mode requires GH_TOKEN or GITHUB_TOKEN in the process environment')
    request = urllib.request.Request(f'https://api.github.com/repos/{repository}/actions/artifacts/{artifact_id}/zip',
        headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json','User-Agent':'SweRank-case3-recovery'})
    try:
        urllib.request.build_opener(NoRedirect()).open(request,timeout=90).close()
    except urllib.error.HTTPError as error:
        if error.code in (301,302,303,307,308):
            url=error.headers['Location']
            error.close()
            if not url.startswith('https://'): raise RuntimeError('Non-HTTPS artifact URL') from None
            return url
        status=error.code;error.close()
        raise RuntimeError(f'Artifact URL request HTTP {status}') from None
    raise RuntimeError('Expected a signed artifact download redirect')


class RangeReader(io.RawIOBase):
    def __init__(self,url,block_size=1024*1024):
        self.url=url;self.block_size=block_size;self.position=0;self.cache=collections.OrderedDict();self.bytes_downloaded=0
        response=self._request(0,0)
        with response:
            match=re.fullmatch(r'bytes 0-0/(\d+)',response.headers.get('Content-Range',''))
            if response.status!=206 or not match: raise RuntimeError('Artifact host does not support HTTP Range')
            self.size=int(match.group(1));response.read()

    def _request(self,start,end):
        for attempt in range(5):
            try:
                # The GitHub credential is never attached to the signed storage URL.
                return urllib.request.urlopen(urllib.request.Request(self.url,headers={'Range':f'bytes={start}-{end}'}),timeout=120)
            except (urllib.error.URLError,TimeoutError):
                if attempt==4: raise RuntimeError('Artifact Range request failed after retries') from None
                time.sleep(2**attempt)

    def seekable(self): return True
    def readable(self): return True
    def tell(self): return self.position
    def seek(self,offset,whence=0):
        position=offset if whence==0 else self.position+offset if whence==1 else self.size+offset
        if position<0: raise ValueError('Negative seek')
        self.position=position;return position

    def read(self,size=-1):
        if size is None or size<0: size=self.size-self.position
        end=min(self.size,self.position+size);pieces=[]
        while self.position<end:
            block=self.position//self.block_size;start=block*self.block_size
            if block not in self.cache:
                stop=min(self.size-1,start+self.block_size-1)
                with self._request(start,stop) as response:
                    if response.status!=206 or response.headers.get('Content-Range')!=f'bytes {start}-{stop}/{self.size}':
                        raise RuntimeError('Invalid Range response')
                    data=response.read()
                if len(data)!=stop-start+1: raise RuntimeError('Truncated Range response')
                self.bytes_downloaded+=len(data);self.cache[block]=data
                if len(self.cache)>16:self.cache.popitem(last=False)
            self.cache.move_to_end(block);data=self.cache[block]
            count=min(end-self.position,len(data)-(self.position-start))
            pieces.append(data[self.position-start:self.position-start+count]);self.position+=count
        return b''.join(pieces)
