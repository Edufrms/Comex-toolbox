import io
import socket
from unittest.mock import Mock

import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
import public_http as http
from scraper import EmailScraper

PUBLIC = '93.184.216.34'
PUBLIC_2 = '142.250.72.14'


def addr(ip, port):
    family = socket.AF_INET6 if ':' in ip else socket.AF_INET
    sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', sockaddr)


@pytest.mark.parametrize('url', [
    'https://127.0.0.1/', 'http://10.0.0.1/', 'https://169.254.1.1/',
    'https://[::1]/', 'https://[::ffff:10.1.2.3]/', 'https://[2002:a00:1::]/',
    'https://[64:ff9b::a00:1]/', 'http://224.0.0.1/', 'http://100.64.0.1/',
    'http://192.0.2.1/', 'https://example.invalid:8443/',
    'ftp://example.invalid/', 'http://user:pw@example.invalid/',
    'https://one-label/', 'https://example.invalid\\path',
])
def test_disallowed_destination_never_opens_pool(url, monkeypatch):
    pool = Mock(side_effect=AssertionError('network must not be used'))
    monkeypatch.setattr(http, '_pool', pool)
    with pytest.raises(http.UnsafeDestination):
        http.public_get(url, timeout=1, user_agent='QA')
    pool.assert_not_called()


def test_mixed_dns_rejected(monkeypatch):
    monkeypatch.setattr(http.socket, 'getaddrinfo', lambda host, port, **kw: [addr(PUBLIC, port), addr('10.0.0.1', port)])
    pool = Mock()
    monkeypatch.setattr(http, '_pool', pool)
    with pytest.raises(http.UnsafeDestination):
        http.public_get('https://shop.invalid/', timeout=1, user_agent='QA')
    pool.assert_not_called()


def test_pool_uses_numeric_ip_and_verified_tls_name(monkeypatch):
    calls=[]
    def dns(host, port, **kw):
        calls.append(host)
        return [addr(PUBLIC, port)]
    monkeypatch.setattr(http.socket, 'getaddrinfo', dns)
    d=http.resolve_public_url('https://shop.invalid/contact?q=hello world')
    pool=http._pool(d)
    try:
        c=pool._new_conn()  # instantiate connection object without connecting
        assert c.host==PUBLIC
        assert c.server_hostname=='shop.invalid'
        assert c.assert_hostname=='shop.invalid'
        assert c.cert_reqs=='CERT_REQUIRED'
        assert c.ca_certs
        assert d.target=='/contact?q=hello%20world'
        assert calls==['shop.invalid.']
    finally:
        pool.close()


class FakePool:
    def __init__(self,status,headers=None,data=b''):
        self.response=Mock(status=status, headers=headers or {}, data=data)
        self.calls=[]
        self.closed=False
    def urlopen(self, method, target, **kw):
        self.calls.append((method,target,kw))
        return self.response
    def close(self):
        self.closed=True


def test_redirect_validates_new_domain_and_never_resolves_again_at_connect(monkeypatch):
    seen=[]
    monkeypatch.setattr(http.socket, 'getaddrinfo', lambda h,p,**kw: [addr(PUBLIC if h=='a.invalid.' else PUBLIC_2,p)])
    first=FakePool(302,{'Location':'https://b.invalid/contact'})
    second=FakePool(200,{'Content-Type':'text/html; charset=utf-8'},b'contact: ventas@firma.invalid')
    def pools(dest):
        seen.append(dest)
        return first if len(seen)==1 else second
    monkeypatch.setattr(http,'_pool',pools)
    r=http.public_get('https://a.invalid/',timeout=2,user_agent='QA')
    assert r.status_code==200 and r.text=='contact: ventas@firma.invalid'
    assert [d.address for d in seen]==[PUBLIC,PUBLIC_2]
    assert all(p.closed and p.response.close.called for p in (first,second))
    assert [p.calls[0][2]['headers']['Host'] for p in (first,second)]==['a.invalid','b.invalid']
    assert all(p.calls[0][2]['redirect'] is False and p.calls[0][2]['retries'] is False for p in (first,second))


def test_redirect_to_nonpublic_destination_stops_before_transport(monkeypatch):
    monkeypatch.setattr(http.socket, 'getaddrinfo', lambda h,p,**kw: [addr(PUBLIC,p)])
    first=FakePool(302,{'Location':'https://127.0.0.1/'})
    pool=Mock(return_value=first)
    monkeypatch.setattr(http,'_pool',pool)
    with pytest.raises(http.UnsafeDestination):
        http.public_get('https://a.invalid/',timeout=1,user_agent='QA')
    assert pool.call_count==1 and first.closed and first.response.close.called


def test_redirect_loop_bounded(monkeypatch):
    monkeypatch.setattr(http.socket, 'getaddrinfo', lambda h,p,**kw: [addr(PUBLIC,p)])
    pools=[]
    def factory(dest):
        p=FakePool(302,{'Location':'/again'});pools.append(p);return p
    monkeypatch.setattr(http,'_pool',factory)
    with pytest.raises(http.UnsafeDestination):
        http.public_get('https://a.invalid/',timeout=1,user_agent='QA')
    assert len(pools)==http.MAX_REDIRECTS+1 and all(p.closed for p in pools)


def test_upload_returns_same_excel_schema_for_synthetic_public_pages(monkeypatch,tmp_path):
    monkeypatch.setattr(main,'TEMP_DIR',tmp_path)
    monkeypatch.setattr(http.socket,'getaddrinfo',lambda h,p,**kw: [addr(PUBLIC,p)])
    monkeypatch.setattr('scraper.COMMON_CONTACT_ROUTES',['/contact'])
    monkeypatch.setattr('scraper.time.sleep',lambda _: None)
    calls=[]
    def fake_pool(dest):
        calls.append(dest.target)
        return FakePool(200,{'Content-Type':'text/html; charset=utf-8'},b'<a href="mailto:ventas@firma.invalid">Contacto</a>')
    monkeypatch.setattr(http,'_pool',fake_pool)
    with TestClient(main.app) as client:
        r=client.post('/api/upload',files={'file':('sample.csv',b'url\nshop.invalid\n','text/csv')})
    assert r.status_code==200
    df=pd.read_excel(io.BytesIO(r.content))
    assert list(df.columns)==['url','Correos'] and df.loc[0,'Correos']=='ventas@firma.invalid'
    assert calls==['/','/contact'] and not list(tmp_path.iterdir())


def test_each_contact_route_revalidates_dns(monkeypatch):
    answers=iter([[addr(PUBLIC,443)],[addr('10.0.0.1',443)]])
    monkeypatch.setattr(http.socket,'getaddrinfo',lambda h,p,**kw: next(answers))
    monkeypatch.setattr('scraper.COMMON_CONTACT_ROUTES',['/contact'])
    pool=Mock(return_value=FakePool(200,{'Content-Type':'text/html'},b'contact@firma.invalid'))
    monkeypatch.setattr(http,'_pool',pool)
    _, emails=EmailScraper(delay=0).fetch_url('https://shop.invalid/')
    assert emails=={'contact@firma.invalid'} and pool.call_count==1


@pytest.mark.parametrize('cert_host,success',[('shop.invalid',True),('other.invalid',False)])
def test_real_tls_handshake_on_isolated_socket_pair(tmp_path,monkeypatch,cert_host,success):
    """Use a local socket pair, never a network listener or external service."""
    import shutil
    import ssl
    import subprocess
    import threading
    import urllib3
    if not shutil.which('openssl'):
        pytest.skip('OpenSSL command not available')
    cert,key=tmp_path/'cert.pem',tmp_path/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
        '-keyout',str(key),'-out',str(cert),'-subj',f'/CN={cert_host}',
        '-addext',f'subjectAltName=DNS:{cert_host}'],check=True,capture_output=True)
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert,key)
    names=[]
    ctx.set_servername_callback(lambda sock, name, ctx: names.append(name))
    client_sock,server_sock=socket.socketpair()
    client_sock.settimeout(4);server_sock.settimeout(4)
    got=[]
    def serve():
        try:
            with ctx.wrap_socket(server_sock,server_side=True) as tls:
                request=b''
                while b'\r\n\r\n' not in request:
                    data=tls.recv(4096)
                    if not data:return
                    request+=data
                got.append(request)
                content=b'contact@firma.invalid'
                tls.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\nContent-Length: '+str(len(content)).encode()+b'\r\n\r\n'+content)
        except (ssl.SSLError,OSError):
            pass
        finally:
            server_sock.close()
    thread=threading.Thread(target=serve,daemon=True);thread.start()
    try:
        monkeypatch.setattr(http.socket,'getaddrinfo',lambda h,p,**kw:[addr(PUBLIC,p)])
        monkeypatch.setattr(http.certifi,'where',lambda:str(cert))
        def connect(address,*args,**kwargs):
            assert address==(PUBLIC,443)  # transport receives validated numerical address only
            return client_sock
        monkeypatch.setattr(urllib3.util.connection,'create_connection',connect)
        if success:
            r=http.public_get('https://shop.invalid/contact',timeout=4,user_agent='QA')
            assert r.text=='contact@firma.invalid' and b'Host: shop.invalid' in got[0]
        else:
            with pytest.raises(urllib3.exceptions.SSLError):
                http.public_get('https://shop.invalid/contact',timeout=4,user_agent='QA')
            assert not got
        assert names==['shop.invalid']
    finally:
        client_sock.close();thread.join(timeout=5)
