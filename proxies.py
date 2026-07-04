import urllib.request
import threading
import time
import socks
import ssl

PROXY_SOURCES = {
    socks.HTTP: "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    socks.SOCKS4: "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks4.txt",
    socks.SOCKS5: "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt"
}

# Shared list of all proxies in format: (proxy_type, ip, port)
proxies_pool = []
pool_lock = threading.Lock()
is_loading = True

def download_source(url):
    try:
        req = urllib.request.Request(
            url, 
            headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
        )
        context = ssl._create_unverified_context()
        with urllib.request.urlopen(req, timeout=10, context=context) as response:
            content = response.read().decode('utf-8')
            lines = content.splitlines()
            result = []
            for line in lines:
                line = line.strip()
                if line and ":" in line:
                    parts = line.split(":")
                    if len(parts) == 2:
                        ip = parts[0]
                        try:
                            port = int(parts[1])
                            result.append((ip, port))
                        except ValueError:
                            continue
            return result
    except Exception as e:
        print(f"[!] Error fetching proxies from {url}: {e}")
        return []

def scrape_proxies():
    global proxies_pool, is_loading
    new_pool = []
    
    # Scrape each source
    for ptype, url in PROXY_SOURCES.items():
        proxies = download_source(url)
        for ip, port in proxies:
            new_pool.append((ptype, ip, port))
            
    if new_pool:
        with pool_lock:
            proxies_pool = new_pool
        print(f"[+] Successfully scraped {len(proxies_pool)} proxies.")
    else:
        print("[!] No proxies scraped. Pool unchanged.")
        
    is_loading = False

def start_refresher(interval_sec=900): # 15 minutes default
    def loop():
        # Immediate scrape on start
        scrape_proxies()
        while True:
            time.sleep(interval_sec)
            scrape_proxies()
            
    t = threading.Thread(target=loop, daemon=True)
    t.start()

def get_proxy_count_str():
    if is_loading and not proxies_pool:
        return "Yükleniyor... / Loading..."
    
    # Count types
    http_c = 0
    s4_c = 0
    s5_c = 0
    
    with pool_lock:
        for ptype, _, _ in proxies_pool:
            if ptype == socks.HTTP:
                http_c += 1
            elif ptype == socks.SOCKS4:
                s4_c += 1
            elif ptype == socks.SOCKS5:
                s5_c += 1
                
    total = len(proxies_pool)
    if total == 0:
        return "0"
        
    return f"{total:,} (socks5: {s5_c:,} | socks4: {s4_c:,} | http: {http_c:,})"
