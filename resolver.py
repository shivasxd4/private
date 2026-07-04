"""
X-KILLER Origin IP Resolver
============================
Cloudflare arkasındaki gerçek sunucu IP'sini bulmaya çalışır.

Yöntemler:
  1. Direkt DNS → CF IP kontrolü
  2. Subdomain taraması (mail, ftp, direct, cpanel, vb.)
  3. MX kayıtları → IP çözümleme
  4. SPF/TXT kayıtları → IP aralıkları
  5. crt.sh sertifika şeffaflık logu → subdomain keşfi
  6. IPv6 kaydı (CF çoğu zaman IPv6 proxy'lemez)
"""

import socket
import ssl
import urllib.request
import urllib.error
import json
import re
import ipaddress
import threading
import time

# ══════════════════════════════════════════════════════════════
# CLOUDFLARE IP ARALIKLARI
# https://www.cloudflare.com/ips-v4/
# ══════════════════════════════════════════════════════════════
CF_RANGES_V4 = [
    '173.245.48.0/20', '103.21.244.0/22', '103.22.200.0/22',
    '103.31.4.0/22',   '141.101.64.0/18', '108.162.192.0/18',
    '190.93.240.0/20', '188.114.96.0/20', '197.234.240.0/22',
    '198.41.128.0/17', '162.158.0.0/15',  '104.16.0.0/13',
    '104.24.0.0/14',   '172.64.0.0/13',   '131.0.72.0/22',
]
CF_NETS = [ipaddress.ip_network(r) for r in CF_RANGES_V4]

# Taranacak subdomain listesi
SUBDOMAINS = [
    'mail', 'smtp', 'pop', 'imap', 'webmail', 'mx', 'mx1', 'mx2',
    'ftp', 'direct', 'direct-connect', 'origin', 'server', 'host',
    'cpanel', 'whm', 'webdisk', 'autodiscover', 'autoconfig',
    'ns', 'ns1', 'ns2', 'ns3', 'dns', 'dns1', 'dns2',
    'dev', 'staging', 'test', 'beta', 'api', 'backend', 'admin',
    'panel', 'portal', 'remote', 'vpn', 'ssh', 'sftp',
    'static', 'assets', 'media', 'cdn', 'img', 'images',
    'shop', 'store', 'blog', 'forum', 'wiki', 'docs',
    'old', 'new', 'v1', 'v2', 'mobile', 'm', 'app',
    'secure', 'ssl', 'www2', 'web', 'site',
]

# ══════════════════════════════════════════════════════════════
# YARDIMCI FONKSİYONLAR
# ══════════════════════════════════════════════════════════════

def is_cf_ip(ip: str) -> bool:
    """IP'nin Cloudflare'e ait olup olmadığını kontrol eder."""
    try:
        addr = ipaddress.ip_address(ip)
        return any(addr in net for net in CF_NETS)
    except Exception:
        return False

def resolve_a(domain: str, timeout: float = 3.0) -> list:
    """Domain'in A kayıtlarını döndürür."""
    try:
        socket.setdefaulttimeout(timeout)
        _, _, ips = socket.gethostbyname_ex(domain)
        return list(set(ips))
    except Exception:
        return []

def resolve_aaaa(domain: str) -> list:
    """Domain'in AAAA (IPv6) kayıtlarını döndürür."""
    try:
        infos = socket.getaddrinfo(domain, None, socket.AF_INET6)
        return list(set(info[4][0] for info in infos))
    except Exception:
        return []

def http_get(url: str, timeout: int = 8) -> str:
    """Basit HTTP GET, hata durumunda boş string döner."""
    try:
        req = urllib.request.Request(
            url,
            headers={'User-Agent': 'Mozilla/5.0 (compatible; SecurityResearcher/1.0)'}
        )
        ctx = ssl._create_unverified_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.read().decode('utf-8', errors='replace')
    except Exception:
        return ''

def clean_domain(raw: str) -> str:
    """URL'den domain çıkarır."""
    raw = raw.strip().lower()
    raw = raw.replace('https://', '').replace('http://', '')
    raw = raw.split('/')[0].split(':')[0].split('?')[0]
    return raw

# ══════════════════════════════════════════════════════════════
# YÖNTEM 1: Direkt DNS
# ══════════════════════════════════════════════════════════════

def check_direct_dns(domain: str) -> list:
    """Ana domain ve www subdomain'ini çözer, CF dışı IP'leri döndürür."""
    found = []
    for d in [domain, f'www.{domain}']:
        for ip in resolve_a(d):
            cf = is_cf_ip(ip)
            found.append({'subdomain': d, 'ip': ip, 'is_cf': cf, 'method': 'DNS-A'})
        for ip in resolve_aaaa(d):
            found.append({'subdomain': d, 'ip': ip, 'is_cf': False, 'method': 'DNS-AAAA'})
    return found

# ══════════════════════════════════════════════════════════════
# YÖNTEM 2: Subdomain Taraması
# ══════════════════════════════════════════════════════════════

def scan_subdomains(domain: str, progress_cb=None) -> list:
    """
    SUBDOMAINS listesindeki her subdomain'i paralel olarak çözer.
    CF dışı IP bulunanları döndürür.
    """
    found = []
    lock = threading.Lock()

    def check(sub):
        full = f"{sub}.{domain}"
        ips = resolve_a(full)
        for ip in ips:
            cf = is_cf_ip(ip)
            with lock:
                found.append({'subdomain': full, 'ip': ip, 'is_cf': cf, 'method': 'subdomain-scan'})
        if progress_cb and ips:
            progress_cb(full, ips)

    threads = []
    for sub in SUBDOMAINS:
        t = threading.Thread(target=check, args=(sub,), daemon=True)
        t.start()
        threads.append(t)

    for t in threads:
        t.join(timeout=5)

    return found

# ══════════════════════════════════════════════════════════════
# YÖNTEM 3: MX Kayıtları
# ══════════════════════════════════════════════════════════════

def check_mx(domain: str) -> list:
    """
    MX kayıtları genellikle CF proxy'si dışındadır.
    nslookup yerine raw DNS sorgusu kullanır.
    """
    found = []
    try:
        # socket üzerinden basit MX çözümleme
        # MX hostnames'ini resolve et
        import subprocess
        result = subprocess.run(
            ['nslookup', '-type=MX', domain],
            capture_output=True, text=True, timeout=5
        )
        mx_hosts = re.findall(r'mail exchanger\s*=\s*\d+\s+(\S+)', result.stdout, re.IGNORECASE)
        mx_hosts += re.findall(r'MX preference\s*=\s*\d+,\s*mail exchanger\s*=\s*(\S+)', result.stdout, re.IGNORECASE)

        for mx in mx_hosts:
            mx = mx.strip().rstrip('.')
            for ip in resolve_a(mx):
                cf = is_cf_ip(ip)
                found.append({'subdomain': f'MX:{mx}', 'ip': ip, 'is_cf': cf, 'method': 'MX-record'})
    except Exception:
        pass
    return found

# ══════════════════════════════════════════════════════════════
# YÖNTEM 4: SPF / TXT Kayıtları
# ══════════════════════════════════════════════════════════════

def check_spf(domain: str) -> list:
    """SPF kayıtlarındaki ip4: ve ip6: direktiflerinden IP çıkarır."""
    found = []
    try:
        import subprocess
        result = subprocess.run(
            ['nslookup', '-type=TXT', domain],
            capture_output=True, text=True, timeout=5
        )
        txt = result.stdout

        # ip4: direktifleri
        ipv4s = re.findall(r'ip4:([\d./]+)', txt)
        for ip_or_cidr in ipv4s:
            if '/' in ip_or_cidr:
                # CIDR aralığı — ilk IP'yi al
                ip = ip_or_cidr.split('/')[0]
            else:
                ip = ip_or_cidr
            cf = is_cf_ip(ip)
            found.append({'subdomain': f'SPF:ip4', 'ip': ip, 'is_cf': cf, 'method': 'SPF-TXT'})

        # include: direktifleri — subdomain olarak çöz
        includes = re.findall(r'include:([\w.\-]+)', txt)
        for inc in includes:
            for ip in resolve_a(inc):
                cf = is_cf_ip(ip)
                found.append({'subdomain': f'SPF:include:{inc}', 'ip': ip, 'is_cf': cf, 'method': 'SPF-include'})

    except Exception:
        pass
    return found

# ══════════════════════════════════════════════════════════════
# YÖNTEM 5: crt.sh — Sertifika Şeffaflık Logu
# ══════════════════════════════════════════════════════════════

def check_crtsh(domain: str) -> list:
    """
    crt.sh'ten sertifika loglarını çekerek
    kayıtlı subdomain'leri bulur ve çözer.
    """
    found = []
    try:
        url = f"https://crt.sh/?q=%.{domain}&output=json"
        data = http_get(url, timeout=12)
        if not data:
            return found

        certs = json.loads(data)
        subdomains = set()

        for cert in certs:
            names = cert.get('name_value', '')
            for name in names.split('\n'):
                name = name.strip().lstrip('*.')
                if name.endswith(f'.{domain}') or name == domain:
                    subdomains.add(name)

        # Bulunan subdomain'leri çöz
        threads = []
        lock = threading.Lock()

        def resolve_sub(sub):
            for ip in resolve_a(sub):
                cf = is_cf_ip(ip)
                with lock:
                    found.append({'subdomain': sub, 'ip': ip, 'is_cf': cf, 'method': 'crt.sh'})

        for sub in list(subdomains)[:50]:  # Max 50 subdomain
            t = threading.Thread(target=resolve_sub, args=(sub,), daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join(timeout=5)

    except Exception:
        pass
    return found

# ══════════════════════════════════════════════════════════════
# ANA RESOLVE FONKSİYONU
# ══════════════════════════════════════════════════════════════

def resolve_origin(domain: str) -> dict:
    """
    Tüm yöntemleri çalıştırır ve sonuçları döndürür.

    Returns:
        {
            'domain': str,
            'all_results': [...],
            'origin_candidates': [...],   # CF dışı IP'ler
            'cf_ips': [...],              # CF IP'leri
            'methods_used': [...]
        }
    """
    domain = clean_domain(domain)
    all_results = []
    methods_used = []

    # 1. Direkt DNS
    r = check_direct_dns(domain)
    if r:
        all_results.extend(r)
        methods_used.append('DNS')

    # 2. MX Kayıtları
    r = check_mx(domain)
    if r:
        all_results.extend(r)
        methods_used.append('MX')

    # 3. SPF/TXT
    r = check_spf(domain)
    if r:
        all_results.extend(r)
        methods_used.append('SPF/TXT')

    # 4. Subdomain Tarama
    r = scan_subdomains(domain)
    if r:
        all_results.extend(r)
        methods_used.append('Subdomain-Scan')

    # 5. crt.sh
    r = check_crtsh(domain)
    if r:
        all_results.extend(r)
        methods_used.append('crt.sh')

    # IP bazında tekilleştir
    seen_ips = set()
    unique_results = []
    for item in all_results:
        key = item['ip']
        if key not in seen_ips:
            seen_ips.add(key)
            unique_results.append(item)

    origin_candidates = [r for r in unique_results if not r['is_cf']]
    cf_ips = [r for r in unique_results if r['is_cf']]

    return {
        'domain': domain,
        'all_results': unique_results,
        'origin_candidates': origin_candidates,
        'cf_ips': cf_ips,
        'methods_used': methods_used,
    }

# ══════════════════════════════════════════════════════════════
# TS3 RESOLVER
# TeamSpeak 3 sunucusunun gerçek IP + port bilgisini bulur
# ══════════════════════════════════════════════════════════════

def ts3_resolve(domain: str) -> dict:
    """
    TeamSpeak 3 sunucusunun gerçek IP ve portunu bulmaya çalışır.

    Yöntemler:
      1. DNS SRV  — _ts3._udp.<domain>  (RFC standart TS3 kaydı)
      2. TSDNS    — TCP port 41144 ile doğrudan sunucuya sorgu
      3. DNS-AAAA — IPv6 kaydı (CF genelde proxy'lemez)
      4. Direkt A — domain → IP çözümleme
      5. Subdomain — ts, ts3, teamspeak, voice subdomain tarama
    """
    domain = clean_domain(domain)
    results = []

    # ── 1. DNS SRV via Google DNS-over-HTTPS ─────────────────
    try:
        srv_name = f"_ts3._udp.{domain}"
        url = f"https://dns.google/resolve?name={srv_name}&type=SRV"
        raw = http_get(url, timeout=8)
        if raw:
            data = json.loads(raw)
            for answer in data.get('Answer', []):
                if answer.get('type') == 33:          # SRV = type 33
                    rdata = str(answer.get('data', ''))
                    parts = rdata.split()
                    if len(parts) >= 4:
                        srv_port = int(parts[2])
                        srv_host = parts[3].rstrip('.')
                        for ip in resolve_a(srv_host):
                            results.append({
                                'method': 'DNS-SRV',
                                'host': srv_host,
                                'ip': ip,
                                'port': srv_port,
                                'is_cf': is_cf_ip(ip),
                            })
    except Exception:
        pass

    # ── 2. TSDNS protokolü (TCP 41144) ───────────────────────
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect((domain, 41144))
        s.sendall(domain.encode('utf-8') + b'\n')
        resp = s.recv(512).decode('utf-8', errors='replace').strip()
        s.close()
        if ':' in resp and 'Exception' not in resp:
            ip_part, port_part = resp.rsplit(':', 1)
            ip_part = ip_part.strip()
            port_num = int(port_part.strip())
            results.append({
                'method': 'TSDNS',
                'host': domain,
                'ip': ip_part,
                'port': port_num,
                'is_cf': is_cf_ip(ip_part),
            })
    except Exception:
        pass

    # ── 3. IPv6 (AAAA) ───────────────────────────────────────
    for ip in resolve_aaaa(domain):
        results.append({
            'method': 'DNS-AAAA',
            'host': domain,
            'ip': ip,
            'port': 9987,
            'is_cf': False,
        })

    # ── 4. Direkt A kaydı ────────────────────────────────────
    for ip in resolve_a(domain):
        results.append({
            'method': 'DNS-A',
            'host': domain,
            'ip': ip,
            'port': 9987,
            'is_cf': is_cf_ip(ip),
        })

    # ── 5. TS3 subdomain tarama ──────────────────────────────
    ts3_subs = ['ts', 'ts3', 'teamspeak', 'voice', 'game', 'play']
    for sub in ts3_subs:
        full = f"{sub}.{domain}"
        for ip in resolve_a(full):
            results.append({
                'method': f'Sub:{sub}',
                'host': full,
                'ip': ip,
                'port': 9987,
                'is_cf': is_cf_ip(ip),
            })

    # IP+port tekilleştir
    seen = set()
    unique = []
    for r in results:
        key = (r['ip'], r['port'])
        if key not in seen:
            seen.add(key)
            unique.append(r)

    # En iyi aday: CF olmayan ilk
    best = next((r for r in unique if not r['is_cf']), unique[0] if unique else None)

    return {
        'domain': domain,
        'results': unique,
        'best': best,
    }
