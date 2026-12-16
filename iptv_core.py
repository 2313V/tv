import os
import json
import time
import threading
import shutil
import gzip
import lzma
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests
import re
import urllib.parse
from html.parser import HTMLParser

# ==========================
# CONFIGURAÇÃO INICIAL
# ==========================

CONFIG_FILE = "config.json"
LISTAS_FILE = "listas.json"
PROXIES_FILE = "proxies.json"
USER_AGENT_M3U = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
CANAIS_BONS_FILE = "canais_bons.json"
CANAIS_MORTOS_FILE = "canais_mortos.json"
CANAIS_EXCLUIDOS_FILE = "canais_excluidos.json"
GENEROS_EXCLUIDOS_M3U_FILE = "generos_excluidos_m3u.json"
POSICOES_FILE = "posicoes_reproducao.json"   # onde ficaste em cada filme/série (pré-visualização)
GENEROS_M3U_DIR = "generos_m3u"
GENEROS_META_FILE = os.path.join(GENEROS_M3U_DIR, "_generos.json")
M3U_FINAL_FILE = "lista_final.m3u"
XMLTV_FINAL_FILE = "epg_final.xml"
RELATORIO_FILE = "relatorio.txt"

DEFAULT_THREADS = 20
DEFAULT_TIMEOUT = 5
DEFAULT_XMLTV_ENABLED = True
DEFAULT_SILENT = False
DEFAULT_DEBUG = False
SERVER_PORT = 9999
# Género atribuído a canais que não conseguimos classificar. O prefixo "~ "
# garante que fica no fim de qualquer ordenação alfabética (no TiviMate e
# em qualquer outro leitor), ao contrário de "Outros" que ficaria no meio.
GENERO_OUTROS = "~ Outros"
IDIOMA_OUTROS = "Outros"  # não aparece em grupos -- não muda

# Prioridade padrão
DEFAULT_PRIORIDADE = ["4k", "fullhd", "hd", "normal", "sd"]

# ==========================
# CORES
# ==========================

def c_azul(t): return f"\033[94m{t}\033[0m"
def c_verde(t): return f"\033[92m{t}\033[0m"
def c_vermelho(t): return f"\033[91m{t}\033[0m"
def c_amarelo(t): return f"\033[93m{t}\033[0m"
def c_cinza(t): return f"\033[90m{t}\033[0m"

# ==========================
# JSON
# ==========================

def load_json(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except:
        return default

def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

# ==========================
# LOGS
# ==========================

def log(msg, silent=False):
    if not silent:
        print(msg)

def debug_log(msg, debug=False):
    if debug:
        print(c_cinza(f"[DEBUG] {msg}"))

# ==========================
# CONFIG
# ==========================

def load_config():
    cfg = load_json(CONFIG_FILE, {})
    cfg.setdefault("threads", DEFAULT_THREADS)
    cfg.setdefault("timeout", DEFAULT_TIMEOUT)
    cfg.setdefault("xmltv_enabled", DEFAULT_XMLTV_ENABLED)
    cfg.setdefault("silent", DEFAULT_SILENT)
    cfg.setdefault("debug", DEFAULT_DEBUG)
    cfg.setdefault("prioridade", DEFAULT_PRIORIDADE)
    save_config(cfg)
    return cfg

def save_config(cfg):
    save_json(CONFIG_FILE, cfg)

# ==========================
# NORMALIZAÇÃO DE NOMES
# ==========================

def normalizar_nome(extinf):
    if not extinf:
        return "desconhecido"

    if "," in extinf:
        nome = extinf.split(",", 1)[1]
    else:
        nome = extinf

    nome = nome.lower()
    nome = re.sub(r"[^a-z0-9]+", "", nome)
    return nome

# ==========================
# DETETAR QUALIDADE
# ==========================

def detetar_qualidade(extinf):
    if not extinf:
        return "normal"

    t = extinf.lower()

    if "4k" in t or "uhd" in t:
        return "4k"
    if "fullhd" in t or "fhd" in t or "1080" in t:
        return "fullhd"
    if "hd" in t or "720" in t:
        return "hd"
    if "sd" in t or "480" in t:
        return "sd"

    return "normal"

# ==========================
# DEDUPLICAÇÃO INTELIGENTE
# ==========================

def deduplicar_canais(canais, cfg):
    """Quando o mesmo canal aparece em mais que uma lista, escolhe qual
    versão fica, por esta ordem de prioridade:
    1. Lista marcada como "Confiável" -- ganha sempre, mesmo com qualidade
       pior (ex: uma lista corrigida do Pluto TV vence uma lista normal
       que tenha o mesmo canal, mas com o problema do loop).
    2. Idioma: PT > ES > EN > Outros.
    3. Qualidade (4k > fullhd > hd > sd > normal), como já era."""
    prioridade = cfg["prioridade"]
    debug = cfg["debug"]

    listas = load_listas()
    indices_confiaveis = {i for i, l in enumerate(listas, start=1) if l.get("fonte_confiavel")}
    ordem_idioma = {"PT": 0, "ES": 1, "EN": 2}  # o que não estiver aqui (ex: "Outros") cai no 3

    # Listas marcadas para manter repetidos (ex: pastas do iptv-org) passam
    # todas, sem competir com mais nenhuma.
    indices_manter = {i for i, l in enumerate(listas, start=1) if e_lista_pasta(l)}

    grupos = {}
    finais = []
    for c in canais:
        if c.get("lista_origem") in indices_manter:
            finais.append(c)
            continue
        nome_norm = normalizar_nome(c["extinf"])
        grupos.setdefault(nome_norm, []).append(c)

    for nome, lista in grupos.items():
        lista.sort(
            key=lambda c: (
                0 if c.get("lista_origem") in indices_confiaveis else 1,
                ordem_idioma.get(idioma_efetivo(c), 3),
                prioridade.index(detetar_qualidade(c["extinf"]))
                if detetar_qualidade(c["extinf"]) in prioridade else len(prioridade)
            )
        )

        melhor = lista[0]
        finais.append(melhor)

        debug_log(f"Escolhido para {nome}: {melhor['extinf']}", debug)

    return finais

# ==========================
# LISTAS
# ==========================

def load_listas():
    return load_json(LISTAS_FILE, [])

def save_listas(listas):
    save_json(LISTAS_FILE, listas)


def ver_proxies():
    return load_json(PROXIES_FILE, [])


def guardar_proxies(lista):
    save_json(PROXIES_FILE, lista)


def obter_proxies_de_url(url):
    """Vai buscar a lista de proxies (texto puro, uma linha por proxy, ex:
    "socks5://1.2.3.4:1080") -- sempre em tempo real, nunca uma cópia
    guardada, porque proxies gratuitos e públicos mudam constantemente
    (a maioria morre em minutos/horas)."""
    resp = requests.get(url, timeout=15)
    linhas = resp.text.splitlines()
    return [l.strip() for l in linhas if l.strip() and "://" in l.strip()]


def testar_canal_com_proxy(url_canal, proxy, timeout=6):
    """Testa se um canal responde através de um proxy específico (formato
    scheme://ip:porta, ex: "socks5://1.2.3.4:1080"). Devolve (sucesso,
    latência em ms)."""
    proxies = {"http": proxy, "https": proxy}
    inicio = time.time()
    try:
        resp = requests.get(url_canal, proxies=proxies, timeout=timeout,
                            headers={"User-Agent": USER_AGENT_M3U}, stream=True)
        ok = resp.status_code < 400
        resp.close()
        return (ok, round((time.time() - inicio) * 1000, 1)) if ok else (False, None)
    except Exception:
        return False, None


def testar_canal_com_lista_proxies(url_canal, url_lista_proxies, cfg, log_fn=None, progress_fn=None):
    """Testa um canal através de TODOS os proxies de uma lista, em paralelo
    -- vai buscar a lista de cada vez (nunca uma cópia antiga), e devolve
    os que conseguiram ligar com sucesso (proxy, latência), ordenados pelo
    mais rápido primeiro. Só confirma a LIGAÇÃO -- não chega a reproduzir
    o vídeo através do proxy."""
    _emit(c_azul("A buscar a lista de proxies (em tempo real)..."), cfg, log_fn)
    try:
        proxies = obter_proxies_de_url(url_lista_proxies)
    except Exception as e:
        _emit(c_vermelho(f"Falha ao buscar a lista de proxies: {e}"), cfg, log_fn)
        return []

    if not proxies:
        _emit(c_vermelho("A lista de proxies está vazia ou não foi possível ler."), cfg, log_fn)
        return []

    total = len(proxies)
    _emit(c_azul(f"{total} proxies encontrados -- a testar todos em paralelo (pode demorar, "
                "muitos proxies gratuitos estão mortos/lentos)..."), cfg, log_fn)

    testados = 0
    lock = threading.Lock()

    def worker(proxy):
        nonlocal testados
        ok, lat = testar_canal_com_proxy(url_canal, proxy)
        with lock:
            testados += 1
            if progress_fn:
                progress_fn(int(testados / total * 100))
        return proxy, ok, lat

    with ThreadPoolExecutor(max_workers=30) as executor:
        resultados_todos = list(executor.map(worker, proxies))

    resultados = sorted(
        [(proxy, lat) for proxy, ok, lat in resultados_todos if ok],
        key=lambda x: x[1] if x[1] is not None else 999999
    )

    if resultados:
        _emit(c_verde(f"{len(resultados)} de {total} proxies conseguiram ligar com sucesso:"), cfg, log_fn)
        for proxy, lat in resultados[:15]:
            _emit(f"  {proxy} -- {lat}ms", cfg, log_fn)
    else:
        _emit(c_vermelho(f"Nenhum dos {total} proxies conseguiu ligar agora -- pode continuar "
                          "bloqueado, ou a lista estava toda morta neste momento (tenta outra vez)."),
              cfg, log_fn)

    return resultados


def testar_antigos_filtrado(cfg, log_fn=None, progress_fn=None, indices_listas=None):
    """Re-testa os canais já confirmados como bons (health check). Se
    `indices_listas` for dado, só re-testa os dessas listas -- os das
    outras ficam exatamente como estavam (não re-testados, mas também não
    perdidos). Sem filtro, comporta-se como sempre (testa tudo)."""
    canais_bons = load_json(CANAIS_BONS_FILE, [])
    if not canais_bons:
        _emit(c_vermelho("Não há canais bons guardados para health check."), cfg, log_fn)
        return [], []

    if indices_listas:
        indices_listas = set(indices_listas)
        a_testar = [c for c in canais_bons if c.get("lista_origem") in indices_listas]
        preservados = [c for c in canais_bons if c.get("lista_origem") not in indices_listas]
    else:
        a_testar = canais_bons
        preservados = []

    if not a_testar:
        _emit(c_vermelho("Nenhum canal nas listas escolhidas para testar."), cfg, log_fn)
        return [], []

    mortos_existentes = load_json(CANAIS_MORTOS_FILE, [])

    bons_testados, mortos_novos = testar_lote(a_testar, cfg, log_fn=log_fn, progress_fn=progress_fn)
    bons_testados = aplicar_group_title_por_lista(bons_testados)

    canais_bons_final = ordenar_canais_por_nome(preservados + bons_testados)
    canais_mortos_final = mortos_existentes + mortos_novos

    save_json(CANAIS_BONS_FILE, canais_bons_final)
    save_json(CANAIS_MORTOS_FILE, canais_mortos_final)
    escrever_m3u_final(canais_bons_final)

    _emit(c_verde("Health check concluído."), cfg, log_fn)
    _emit(f"Canais bons: {len(canais_bons_final)} (testados agora: {len(bons_testados)})", cfg, log_fn)
    _emit(f"Canais mortos (novos): {len(mortos_novos)}", cfg, log_fn)
    emitir_resumo_por_lista(bons_testados, mortos_novos, cfg, log_fn)

    return canais_bons_final, canais_mortos_final


def emitir_resumo_por_lista(canais_bons, canais_mortos, cfg, log_fn=None):
    """Mostra no log quantos canais ficaram vivos/mortos, por lista de
    origem -- mais fácil perceber se uma lista específica está com
    problemas, sem teres de ir contar à mão. Usado por qualquer operação
    de teste/reprocessamento (Reprocessar tudo, Testar lista final ativa,
    Testar listas novas, Reprocessar uma lista)."""
    listas = load_listas()
    nomes = {i: (l.get("nome") or f"Lista {i}") for i, l in enumerate(listas, start=1)}

    contagem_bons = {}
    contagem_mortos = {}
    for c in canais_bons:
        idx = c.get("lista_origem")
        contagem_bons[idx] = contagem_bons.get(idx, 0) + 1
    for c in canais_mortos:
        idx = c.get("lista_origem")
        contagem_mortos[idx] = contagem_mortos.get(idx, 0) + 1

    todos_indices = sorted(set(contagem_bons) | set(contagem_mortos),
                           key=lambda x: (x is None, x))
    if not todos_indices:
        return

    _emit(c_azul("Resumo por lista:"), cfg, log_fn)
    for idx in todos_indices:
        nome = nomes.get(idx, "Sem lista") if idx is not None else "Sem lista"
        b = contagem_bons.get(idx, 0)
        m = contagem_mortos.get(idx, 0)
        _emit(f"  {nome}: {b} vivos, {m} mortos", cfg, log_fn)

def add_listas():
    listas = load_listas()
    n = int(input("Quantas listas quer adicionar: "))
    for i in range(n):
        url = input(f"URL da lista {i+1}: ").strip()
        if url:
            listas.append({
                "url": url,
                "added_at": time.time(),
                "testada": False
            })
    save_listas(listas)
    print(c_verde("Listas adicionadas."))

def add_listas_multilinha(texto, texto_nomes=""):
    """
    Versão para UI: recebe um bloco de texto com várias URLs (uma por linha)
    e, opcionalmente, um segundo bloco com os nomes correspondentes (mesma
    posição/linha). Linhas de nome em branco ou em falta ficam sem nome
    próprio -- nesse caso o group-title cai para "Lista N" automático.
    """
    listas = load_listas()
    urls = texto.splitlines()
    nomes = texto_nomes.splitlines() if texto_nomes else []

    novas = 0
    for i, linha in enumerate(urls):
        url = linha.strip()
        if not url:
            continue
        nome = nomes[i].strip() if i < len(nomes) and nomes[i].strip() else None
        entrada = {"url": url, "added_at": time.time(), "testada": False}
        if nome:
            entrada["nome"] = nome
        listas.append(entrada)
        novas += 1
    save_listas(listas)
    print(c_verde(f"{novas} listas adicionadas a partir de texto multilinha."))
    return novas

def remover_lista_por_indice(idx):
    """Versão para UI (sem input()) de remover_listas(). idx é 1-based,
    igual à numeração mostrada em 'Ver listas atuais' / 'Lista N'."""
    listas = load_listas()
    if not (1 <= idx <= len(listas)):
        return None
    removida = listas.pop(idx - 1)
    save_listas(listas)
    return removida


def editar_lista_por_indice(idx, nome=None, epg_url=None):
    """Atualiza o nome e/ou o epg_url de uma lista já existente (idx 1-based).
    Passar string vazia remove esse campo; passar None deixa-o como está."""
    listas = load_listas()
    if not (1 <= idx <= len(listas)):
        return False
    if nome is not None:
        if nome:
            listas[idx - 1]["nome"] = nome
        else:
            listas[idx - 1].pop("nome", None)
    if epg_url is not None:
        if epg_url:
            listas[idx - 1]["epg_url"] = epg_url
        else:
            listas[idx - 1].pop("epg_url", None)
    save_listas(listas)
    return True


def guardar_listas_completas(listas):
    """Substitui listas.json por completo -- usado pela tabela editável da UI,
    que reconstrói toda a lista de uma vez a partir do que está nas caixas."""
    save_listas(listas)
    return True


def remover_listas():
    listas = load_listas()
    if not listas:
        print(c_vermelho("Não há listas guardadas."))
        return
    print(c_azul("Listas atuais:"))
    for i, l in enumerate(listas, start=1):
        print(f"{i}) {l['url']}")
    idx = input("Número da lista a remover (ou vazio para cancelar): ").strip()
    if not idx:
        return
    try:
        idx = int(idx)
        if 1 <= idx <= len(listas):
            removed = listas.pop(idx - 1)
            save_listas(listas)
            print(c_verde(f"Removida: {removed['url']}"))
        else:
            print(c_vermelho("Índice inválido."))
    except:
        print(c_vermelho("Entrada inválida."))

def ver_listas():
    listas = load_listas()
    if not listas:
        print(c_vermelho("Não há listas guardadas."))
        return []
    print(c_azul("Listas atuais:"))
    for i, l in enumerate(listas, start=1):
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(l.get("added_at", time.time())))
        print(f"{i}) {l['url']} (adicionada em {ts})")
    return listas

def resumo_canais():
    """
    Lê o estado atual em disco (sem reprocessar nada) -- para a UI mostrar
    o que já foi feito: quantas listas, quantos canais bons/mortos, e quando
    foi a última atualização.
    """
    bons = load_json(CANAIS_BONS_FILE, [])
    mortos = load_json(CANAIS_MORTOS_FILE, [])
    excluidos = load_json(CANAIS_EXCLUIDOS_FILE, [])
    listas = load_listas()
    ultima_atualizacao = None
    if os.path.exists(CANAIS_BONS_FILE):
        ultima_atualizacao = os.path.getmtime(CANAIS_BONS_FILE)
    return {
        "total_listas": len(listas),
        "canais_bons": bons,
        "canais_mortos": mortos,
        "canais_excluidos": excluidos,
        "ultima_atualizacao": ultima_atualizacao,
    }


def exportar_listas():
    listas = load_listas()
    if not listas:
        print(c_vermelho("Não há listas para exportar."))
        return
    fname = input("Nome do ficheiro para exportar (ex: listas_export.json): ").strip()
    if not fname:
        fname = "listas_export.json"
    save_json(fname, listas)
    print(c_verde(f"Listas exportadas para {fname}."))

def importar_listas():
    fname = input("Nome do ficheiro para importar (ex: listas_export.json): ").strip()
    if not fname or not os.path.exists(fname):
        print(c_vermelho("Ficheiro não encontrado."))
        return
    novas = load_json(fname, [])
    if not isinstance(novas, list):
        print(c_vermelho("Formato inválido."))
        return
    listas = load_listas()
    listas.extend(novas)
    save_listas(listas)
    print(c_verde(f"Importadas {len(novas)} listas."))

# ==========================
# PARSE M3U
# ==========================

def limpar_url_placeholders_anuncios(url):
    """Remove parâmetros de publicidade com marcadores [...] nunca
    substituídos (ex: ads.us_privacy=[US_PRIVACY]) -- esses caracteres não
    são válidos numa URL e podem fazer o pedido falhar (o servidor de
    anúncios rejeita-os). Os parâmetros em si são só de tracking, não
    afetam o conteúdo do stream."""
    if "[" not in url:
        return url
    base, sep, query = url.partition("?")
    if not query:
        return url
    partes_limpas = [p for p in query.split("&") if "[" not in p and "]" not in p]
    if not partes_limpas:
        return base
    return base + "?" + "&".join(partes_limpas)


def ler_m3u_conteudo(conteudo):
    linhas = conteudo.splitlines()
    canais = []
    nome = None
    ua = None
    referrer = None
    for linha in linhas:
        linha = linha.strip()
        if linha.startswith("#EXTINF"):
            nome = linha
            ua = None
            referrer = None
        elif linha.lower().startswith("#extvlcopt:http-user-agent="):
            ua = linha.split("=", 1)[1].strip() or None
        elif linha.lower().startswith("#extvlcopt:http-referrer="):
            referrer = linha.split("=", 1)[1].strip() or None
        elif linha.startswith("http"):
            canal = {
                "extinf": nome,
                "url": limpar_url_placeholders_anuncios(linha)
            }
            # Só guardamos se a lista de origem pedir algo específico
            # (ex: iptv-org) -- não muda nada para as listas normais.
            if ua and ua != USER_AGENT_M3U:
                canal["http_user_agent"] = ua
            if referrer:
                canal["http_referrer"] = referrer
            canais.append(canal)
            ua = None
            referrer = None
    return canais


# ==========================
# PASTAS DO GITHUB COMO LISTA (ex: iptv-org/iptv/streams)
# ==========================

def parse_github_pasta_url(url):
    """Aceita links do tipo https://github.com/<dono>/<repo>/tree/<ramo>/<pasta>
    e devolve (dono, repo, ramo, pasta). Devolve None se não for uma pasta
    do GitHub."""
    m = re.match(r"^https?://(?:www\.)?github\.com/([^/]+)/([^/]+)/tree/([^/]+)/?(.*?)/?$",
                 (url or "").strip())
    if not m:
        return None
    return m.group(1), m.group(2), m.group(3), m.group(4)


TIPOS_PASTA = ("github_pasta", "pasta_indice")


def e_lista_pasta(l):
    """Uma "lista" que na verdade é uma pasta com vários ficheiros .m3u:
    pasta do GitHub ou página-índice de um site (ex: https://i.mjh.nz/all/)."""
    return bool(l.get("tipo") in TIPOS_PASTA or parse_github_pasta_url(l.get("url", "")))


def tipo_de_pasta(url):
    return "github_pasta" if parse_github_pasta_url(url) else "pasta_indice"


class _ExtratorLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for nome, valor in attrs:
                if nome == "href" and valor:
                    self.links.append(valor)


def listar_ficheiros_pasta_indice(url):
    """Lê uma página-índice (lista de links de um site, ex: https://i.mjh.nz/all/)
    e devolve só os links para ficheiros .m3u/.m3u8, ignorando tudo o resto
    (EPG, .xml, .gz, subpastas, link "voltar"...). Cada item:
    {"nome": nome a mostrar, "valor": URL completo, "tamanho": 0}."""
    resp = requests.get(url, timeout=20, headers={"User-Agent": USER_AGENT_M3U})
    if resp.status_code == 404:
        raise RuntimeError("Página não encontrada (confirma o link).")
    resp.raise_for_status()
    base = resp.url or url
    extrator = _ExtratorLinks()
    extrator.feed(resp.text)

    base_dir = urllib.parse.unquote(urllib.parse.urlsplit(base).path)
    if not base_dir.endswith("/"):
        base_dir = base_dir.rsplit("/", 1)[0] + "/"

    vistos = set()
    ficheiros = []
    for href in extrator.links:
        completo = urllib.parse.urljoin(base, href.strip())
        partes = urllib.parse.urlsplit(completo)
        if partes.scheme not in ("http", "https"):
            continue
        caminho = urllib.parse.unquote(partes.path)
        if not caminho.lower().endswith((".m3u", ".m3u8")):
            continue
        sem_fragmento = urllib.parse.urlunsplit((partes.scheme, partes.netloc, partes.path, partes.query, ""))
        if sem_fragmento in vistos:
            continue
        vistos.add(sem_fragmento)
        nome = caminho[len(base_dir):] if caminho.startswith(base_dir) else caminho.rsplit("/", 1)[-1]
        ficheiros.append({"nome": nome or caminho.rsplit("/", 1)[-1], "valor": sem_fragmento, "tamanho": 0})
    if not ficheiros:
        raise RuntimeError("Não encontrei ficheiros .m3u/.m3u8 nessa página "
                           "(pode ser gerada por JavaScript ou ter outro formato).")
    ficheiros.sort(key=lambda f: f["nome"].lower())
    return ficheiros


def listar_ficheiros_pasta(url):
    """Lista os ficheiros .m3u de uma pasta, seja do GitHub ou uma página-índice.
    Devolve [{"nome", "valor", "tamanho"}], onde "valor" é o que fica guardado
    em listas.json (nome do ficheiro no GitHub; URL completo nas páginas-índice)."""
    if parse_github_pasta_url(url):
        return [{"nome": f["nome"], "valor": f["nome"], "tamanho": f.get("tamanho", 0)}
                for f in listar_ficheiros_pasta_github(url)]
    return listar_ficheiros_pasta_indice(url)


def url_raw_ficheiro_pasta(url_pasta, nome):
    dados = parse_github_pasta_url(url_pasta)
    if not dados:
        return None
    dono, repo, ramo, pasta = dados
    caminho = f"{pasta}/{nome}" if pasta else nome
    return f"https://raw.githubusercontent.com/{dono}/{repo}/{ramo}/{urllib.parse.quote(caminho)}"


def listar_ficheiros_pasta_github(url):
    """Pede à API do GitHub a lista de ficheiros .m3/.m3u8 da pasta.
    Devolve [{"nome":..., "tamanho":...}, ...] ordenada por nome.
    Levanta Exception com mensagem legível se algo falhar."""
    dados = parse_github_pasta_url(url)
    if not dados:
        raise ValueError("O link não é uma pasta do GitHub (ex: https://github.com/dono/repo/tree/master/pasta).")
    dono, repo, ramo, pasta = dados
    api = f"https://api.github.com/repos/{dono}/{repo}/contents/{urllib.parse.quote(pasta)}"
    resp = requests.get(api, params={"ref": ramo}, timeout=20,
                        headers={"Accept": "application/vnd.github+json",
                                 "User-Agent": "iptv-manager"})
    if resp.status_code == 403:
        raise RuntimeError("O GitHub recusou o pedido (limite de pedidos sem conta atingido). Tenta daqui a uma hora.")
    if resp.status_code == 404:
        raise RuntimeError("Pasta não encontrada no GitHub (confirma o link).")
    resp.raise_for_status()
    itens = resp.json()
    if not isinstance(itens, list):
        raise RuntimeError("Esse link não é uma pasta (é um ficheiro?).")
    ficheiros = [
        {"nome": i["name"], "tamanho": i.get("size", 0)}
        for i in itens
        if i.get("type") == "file" and i.get("name", "").lower().endswith((".m3u", ".m3u8"))
    ]
    ficheiros.sort(key=lambda f: f["nome"].lower())
    return ficheiros


def obter_canais_da_lista(l, idx, cfg=None, log_fn=None):
    """Devolve os canais de UMA entrada de listas.json (já com lista_origem).
    Para uma lista normal: descarrega o URL. Para uma pasta do GitHub:
    descarrega os ficheiros escolhidos (em paralelo) e junta tudo.
    Levanta exceção se uma lista normal falhar; numa pasta, ficheiros que
    falhem são avisados e os restantes continuam."""
    if not e_lista_pasta(l):
        resp = requests.get(l["url"], timeout=10, headers={"User-Agent": USER_AGENT_M3U})
        canais = ler_m3u_conteudo(resp.text)
        for c in canais:
            c["lista_origem"] = idx
        return canais

    ficheiros = l.get("ficheiros") or []
    if not ficheiros:
        raise RuntimeError("Pasta sem ficheiros escolhidos (usa 'Editar ficheiros' na página Listas).")

    e_github = bool(parse_github_pasta_url(l["url"])) and l.get("tipo") != "pasta_indice"

    def baixar(entrada):
        if e_github:   # no GitHub guardamos só o nome do ficheiro
            raw = url_raw_ficheiro_pasta(l["url"], entrada)
            nome = entrada
            hdr = {"User-Agent": "iptv-manager"}
        else:          # nas páginas-índice guardamos o URL completo
            raw = entrada
            nome = urllib.parse.unquote(urllib.parse.urlsplit(entrada).path).rsplit("/", 1)[-1]
            hdr = {"User-Agent": USER_AGENT_M3U}
        r = requests.get(raw, timeout=30, headers=hdr)
        r.raise_for_status()
        return nome, ler_m3u_conteudo(r.text)

    canais = []
    vistos = set()
    with ThreadPoolExecutor(max_workers=8) as ex:
        futuros = [ex.submit(baixar, n) for n in ficheiros]
        for fut in futuros:
            try:
                nome, lote = fut.result()
            except Exception as e:
                _emit(c_vermelho(f"Falha ao carregar ficheiro da pasta: {e}"), cfg or {}, log_fn)
                continue
            novos = 0
            for c in lote:
                if c["url"] in vistos:   # o mesmo URL exato nunca entra duas vezes
                    continue
                vistos.add(c["url"])
                c["lista_origem"] = idx
                c["ficheiro_origem"] = nome
                canais.append(c)
                novos += 1
            _emit(c_verde(f"  {nome}: {novos} canais"), cfg or {}, log_fn)
    if "iptv-org" in l.get("url", ""):
        # só os ficheiros streams/ do iptv-org vêm sem género nem logo
        return enriquecer_canais_iptv_org(canais, cfg, log_fn)
    return canais


# ---- Género e logo dos canais do iptv-org (base de dados à parte) ----
# Os ficheiros streams/*.m3u não trazem group-title nem tvg-logo. O projeto
# publica essa informação em https://iptv-org.github.io/api/ (channels.json
# e logos.json), ligada ao canal pelo id (o tvg-id sem o "@SD"/"@HD").
IPTV_ORG_API = "https://iptv-org.github.io/api"
IPTV_ORG_CACHE_FILE = "iptv_org_cache.json"
IPTV_ORG_CACHE_HORAS = 24

CATEGORIAS_IPTV_ORG = {
    "xxx": "Adultos", "sports": "Desporto", "news": "Notícias", "movies": "Filmes",
    "series": "Séries", "kids": "Animação", "animation": "Animação", "music": "Música",
    "documentary": "Documentários", "entertainment": "Entretenimento", "comedy": "Comédia",
    "culture": "Cultura", "education": "Educação", "cooking": "Cozinha", "family": "Família",
    "business": "Negócios", "religious": "Religião", "classic": "Clássicos",
    "lifestyle": "Lifestyle", "science": "Ciência", "travel": "Viagens",
    "weather": "Meteorologia", "outdoor": "Natureza", "auto": "Motores",
    "shop": "Compras", "legislative": "Parlamento", "public": "Serviço público",
    "relax": "Relax", "general": "Geral",
}
# Quando um canal tem várias categorias, ganha a mais específica (a "general"
# fica sempre para o fim; "xxx" primeiro para nunca ficar escondido noutro grupo).
ORDEM_CATEGORIAS_IPTV_ORG = [
    "xxx", "sports", "news", "movies", "series", "kids", "animation", "music",
    "documentary", "cooking", "comedy", "religious", "weather", "science", "travel",
    "auto", "outdoor", "shop", "classic", "education", "culture", "family",
    "business", "lifestyle", "legislative", "relax", "entertainment", "public", "general",
]


def _id_canal_iptv_org(extinf):
    m = re.search(r'tvg-id="([^"]*)"', extinf or "")
    if not m or not m.group(1):
        return None
    return m.group(1).split("@")[0].strip() or None


def escolher_categoria_iptv_org(categorias, nsfw=False):
    cats = [str(x).lower() for x in (categorias or [])]
    if nsfw and "xxx" not in cats:
        cats.append("xxx")
    for cat in ORDEM_CATEGORIAS_IPTV_ORG:
        if cat in cats:
            return CATEGORIAS_IPTV_ORG[cat]
    for cat in cats:   # categoria nova que ainda não conhecemos
        if cat in CATEGORIAS_IPTV_ORG:
            return CATEGORIAS_IPTV_ORG[cat]
    return None


def obter_dados_iptv_org(cfg=None, log_fn=None):
    """Devolve ({id: categoria_pt}, {id: url_logo}). Descarrega channels.json
    e logos.json no máximo 1x por dia e guarda uma versão compacta em disco;
    se o download falhar usa a cache antiga; sem cache devolve ({}, {})."""
    cfg = cfg or {}
    cache = load_json(IPTV_ORG_CACHE_FILE, {})
    recente = cache.get("gerado_em") and (time.time() - cache["gerado_em"]) < IPTV_ORG_CACHE_HORAS * 3600
    if not recente:
        try:
            _emit(c_azul("A obter géneros e logos do iptv-org (1x por dia)..."), cfg, log_fn)
            hdr = {"User-Agent": "iptv-manager"}
            r1 = requests.get(f"{IPTV_ORG_API}/channels.json", timeout=60, headers=hdr)
            r1.raise_for_status()
            categorias = {}
            for ch in r1.json():
                cat = escolher_categoria_iptv_org(ch.get("categories"), bool(ch.get("is_nsfw")))
                if ch.get("id") and cat:
                    categorias[ch["id"]] = cat
            logos = {}
            try:
                r2 = requests.get(f"{IPTV_ORG_API}/logos.json", timeout=60, headers=hdr)
                r2.raise_for_status()
                for lg in r2.json():
                    if lg.get("channel") and lg.get("url") and lg["channel"] not in logos:
                        logos[lg["channel"]] = lg["url"]
            except Exception as e:
                _emit(c_amarelo(f"Logos do iptv-org indisponíveis: {e}"), cfg, log_fn)
                logos = cache.get("logos", {})
            cache = {"gerado_em": time.time(), "categorias": categorias, "logos": logos}
            save_json(IPTV_ORG_CACHE_FILE, cache)
            _emit(c_verde(f"iptv-org: {len(categorias)} canais com género, {len(logos)} com logo."), cfg, log_fn)
        except Exception as e:
            if cache.get("categorias"):
                _emit(c_amarelo(f"Sem acesso ao iptv-org ({e}); a usar a cache antiga."), cfg, log_fn)
            else:
                _emit(c_amarelo(f"Sem acesso ao iptv-org ({e}); géneros só por palavras no nome."), cfg, log_fn)
    return cache.get("categorias", {}), cache.get("logos", {})


def enriquecer_canais_iptv_org(canais, cfg=None, log_fn=None):
    """Para canais SEM group-title (os ficheiros streams/ do iptv-org),
    preenche o group-title com o género da base de dados do projeto e o
    tvg-logo, se faltar. Canais sem correspondência ficam como estão (a app
    tenta depois as palavras no nome). Nunca falha: sem rede, não faz nada."""
    sem_grupo = [c for c in canais
                 if c.get("extinf") and not re.search(r'group-title="[^"]+"', c["extinf"])]
    if not sem_grupo:
        return canais
    try:
        categorias, logos = obter_dados_iptv_org(cfg, log_fn)
    except Exception as e:
        _emit(c_amarelo(f"Não foi possível obter dados do iptv-org: {e}"), cfg or {}, log_fn)
        return canais
    if not categorias and not logos:
        return canais

    com_genero = com_logo = 0
    for c in sem_grupo:
        cid = _id_canal_iptv_org(c["extinf"])
        if not cid:
            continue
        extra = ""
        genero = categorias.get(cid)
        if genero:
            extra += f' group-title="{genero}"'
            com_genero += 1
        if logos.get(cid) and "tvg-logo=" not in c["extinf"]:
            extra += f' tvg-logo="{logos[cid]}"'
            com_logo += 1
        if extra:
            atributos, sep, nome = c["extinf"].partition(",")
            c["extinf"] = atributos + extra + sep + nome
    _emit(c_verde(f"iptv-org: {com_genero} canais com género e {com_logo} com logo "
                  f"(de {len(sem_grupo)} sem grupo)."), cfg or {}, log_fn)
    return canais


def _headers_canal(canal):
    h = {"User-Agent": canal.get("http_user_agent") or USER_AGENT_M3U}
    if canal.get("http_referrer"):
        h["Referer"] = canal["http_referrer"]
    return h


def _linhas_opts_canal(c):
    """Linhas #EXTVLCOPT a escrever antes do URL de um canal."""
    linhas = [f"#EXTVLCOPT:http-user-agent={c.get('http_user_agent') or USER_AGENT_M3U}"]
    if c.get("http_referrer"):
        linhas.append(f"#EXTVLCOPT:http-referrer={c['http_referrer']}")
    return linhas


def extrair_epg_url_do_m3u(conteudo):
    """Procura um EPG embutido no cabeçalho do M3U -- ex:
    #EXTM3U url-tvg="http://.../epg.xml" (ou x-tvg-url, variante comum).
    Devolve None se não encontrar nada."""
    primeira_linha = conteudo.splitlines()[0] if conteudo.strip() else ""
    if not primeira_linha.startswith("#EXTM3U"):
        return None
    m = re.search(r'(?:url-tvg|x-tvg-url)="([^"]+)"', primeira_linha)
    return m.group(1) if m else None


# ==========================
# EPG (XMLTV)
# ==========================

def descobrir_epg_urls(cfg, log_fn=None):
    """Para cada lista configurada: usa o epg_url manual se existir, senão
    tenta detetar automaticamente no cabeçalho do M3U (url-tvg/x-tvg-url).
    Devolve a lista de URLs de EPG únicos a descarregar."""
    listas = load_listas()
    urls_epg = []

    for l in listas:
        if l.get("epg_url"):
            if l["epg_url"] not in urls_epg:
                urls_epg.append(l["epg_url"])
            continue
        if e_lista_pasta(l):
            continue  # pastas do GitHub (iptv-org/streams) não trazem EPG embutido
        try:
            resp = requests.get(l["url"], timeout=10, headers={"User-Agent": USER_AGENT_M3U})
            epg_url = extrair_epg_url_do_m3u(resp.text)
            if epg_url:
                _emit(c_verde(f"EPG detetado em {l['url']}: {epg_url}"), cfg, log_fn)
                if epg_url not in urls_epg:
                    urls_epg.append(epg_url)
            else:
                _emit(c_amarelo(f"Sem EPG embutido em {l['url']} (sem url-tvg no cabeçalho)."), cfg, log_fn)
        except Exception as e:
            _emit(c_vermelho(f"Falha ao verificar EPG de {l['url']}: {e}"), cfg, log_fn)

    return urls_epg


def carregar_epg_index():
    """Lê o epg_final.xml e devolve um dicionário: channel_id -> lista de
    (inicio, fim, titulo), ordenada por inicio. Não faz cache aqui -- quem
    chama (a UI) é que decide se quer cachear por mtime do ficheiro."""
    if not os.path.exists(XMLTV_FINAL_FILE):
        return {}
    try:
        arvore = ET.parse(XMLTV_FINAL_FILE)
    except Exception:
        return {}

    index = {}
    for prog in arvore.getroot().findall("programme"):
        canal_id = prog.get("channel")
        if not canal_id:
            continue
        titulo_elem = prog.find("title")
        titulo = titulo_elem.text if titulo_elem is not None and titulo_elem.text else ""
        try:
            inicio = datetime.strptime(prog.get("start", ""), "%Y%m%d%H%M%S %z")
            fim = datetime.strptime(prog.get("stop", ""), "%Y%m%d%H%M%S %z")
        except ValueError:
            continue
        index.setdefault(canal_id, []).append((inicio, fim, titulo))

    for lista in index.values():
        lista.sort(key=lambda x: x[0])
    return index


def programa_atual(epg_index, tvg_id):
    """Devolve o título do programa a dar agora para este tvg-id, ou None se
    não houver EPG real disponível para ele (ou para a hora atual)."""
    if not tvg_id or tvg_id not in epg_index:
        return None
    agora = datetime.now(timezone.utc)
    for inicio, fim, titulo in epg_index[tvg_id]:
        if inicio <= agora < fim:
            return titulo
    return None


def proximo_programa(epg_index, tvg_id):
    """Devolve o título do programa seguinte ao que está a dar agora, para
    este tvg-id. None se não houver EPG ou não houver mais nada a seguir."""
    if not tvg_id or tvg_id not in epg_index:
        return None
    agora = datetime.now(timezone.utc)
    for inicio, fim, titulo in epg_index[tvg_id]:
        if inicio > agora:
            return titulo
    return None


def aplicar_tvg_id_estavel(canais):
    """Para canais sem tvg-id (ou com tvg-id vazio), gera um ID estável a
    partir do nome do canal (ex: "Classic Movie Westerns" ->
    "auto.classicmoviewesterns") e escreve-o no extinf. Sem isto, o
    preenchimento genérico de EPG não tinha nada a que se associar -- e o
    mesmo canal geraria um ID diferente a cada vez, sem isto ser estável
    entre reprocessamentos."""
    for c in canais:
        extinf = c.get("extinf", "")
        if not extinf or "#EXTINF" not in extinf:
            continue
        m = re.search(r'tvg-id="([^"]*)"', extinf)
        if m and m.group(1).strip():
            continue  # já tem um tvg-id válido -- não tocar

        nome_canal = extinf.split(",", 1)[1].strip() if "," in extinf else ""
        sufixo = re.sub(r'[^a-z0-9]', '', nome_canal.lower())
        if not sufixo:
            continue  # nome vazio, não há nada de estável para gerar
        id_estavel = "auto." + sufixo

        if m:
            extinf = re.sub(r'tvg-id="[^"]*"', f'tvg-id="{id_estavel}"', extinf, count=1)
        else:
            extinf = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 tvg-id="{id_estavel}"', 1)
        c["extinf"] = extinf
    return canais


def gerar_epg_generico(canais_bons, ids_cobertos, dias=2, duracao_horas=4):
    """Gera blocos genéricos ("Em direto: <nome>") só para canais cujo
    tvg-id não apareceu em NENHUMA fonte real combinada -- evita que fiquem
    com a grelha completamente vazia, sem fingir ser uma grelha real."""
    raiz = ET.Element("tv")
    agora = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    fim_periodo = agora + timedelta(days=dias)

    feitos = set()
    for c in canais_bons:
        extinf = c.get("extinf", "")
        m = re.search(r'tvg-id="([^"]*)"', extinf)
        tvg_id = m.group(1) if m else ""
        if not tvg_id or tvg_id in ids_cobertos or tvg_id in feitos:
            continue
        feitos.add(tvg_id)
        nome = extinf.split(",", 1)[1].strip() if "," in extinf else tvg_id

        canal_elem = ET.SubElement(raiz, "channel", id=tvg_id)
        ET.SubElement(canal_elem, "display-name").text = nome

        t = agora
        while t < fim_periodo:
            fim = t + timedelta(hours=duracao_horas)
            prog = ET.SubElement(raiz, "programme",
                                 start=t.strftime("%Y%m%d%H%M%S +0000"),
                                 stop=fim.strftime("%Y%m%d%H%M%S +0000"),
                                 channel=tvg_id)
            ET.SubElement(prog, "title").text = f"Em direto: {nome}"
            ET.SubElement(prog, "desc").text = "Conteúdo em direto, sem grelha de programação oficial disponível."
            t = fim

    return raiz


def atualizar_epg(cfg, log_fn=None):
    """Descarrega o(s) EPG detetado(s)/configurado(s), combina-os, e
    acrescenta um preenchimento genérico para canais sem nenhuma
    correspondência real -- tudo num único epg_final.xml. Não toca nos
    canais/listas, exceto para lhes atribuir um tvg-id estável quando não
    tinham nenhum (precisa disso para o preenchimento genérico ter a quem
    se agarrar)."""
    urls_epg = descobrir_epg_urls(cfg, log_fn)

    raiz_combinada = ET.Element("tv")
    total_canais = 0
    total_programas = 0
    sucesso_algum = False
    ids_cobertos = set()

    for url in urls_epg:
        try:
            resp = requests.get(url, timeout=20, headers={"User-Agent": USER_AGENT_M3U})
            conteudo = resp.content
            if url.endswith(".gz"):
                conteudo = gzip.decompress(conteudo)
            elif url.endswith(".xz"):
                conteudo = lzma.decompress(conteudo)
            raiz = ET.fromstring(conteudo)
            n_canais = 0
            n_programas = 0
            for elem in raiz:
                if elem.tag == "channel":
                    n_canais += 1
                    ids_cobertos.add(elem.get("id"))
                elif elem.tag == "programme":
                    n_programas += 1
                    ids_cobertos.add(elem.get("channel"))
                raiz_combinada.append(elem)
            total_canais += n_canais
            total_programas += n_programas
            sucesso_algum = True
            _emit(c_verde(f"EPG combinado: {url} ({n_canais} canais, {n_programas} programas)"),
                  cfg, log_fn)
        except Exception as e:
            _emit(c_vermelho(f"Falha ao descarregar/combinar EPG {url}: {e}"), cfg, log_fn)

    if not urls_epg:
        _emit(c_amarelo("Nenhuma fonte de EPG real encontrada -- só o preenchimento genérico "
                        "vai ser gerado."), cfg, log_fn)

    # Atribui tvg-id estável a quem não tinha, e persiste isso (precisa
    # ficar no canais_bons.json/M3U, não só transitoriamente aqui).
    canais_bons = load_json(CANAIS_BONS_FILE, [])
    if canais_bons:
        canais_bons = aplicar_tvg_id_estavel(canais_bons)
        save_json(CANAIS_BONS_FILE, canais_bons)
        escrever_m3u_final(canais_bons)

    raiz_generico = gerar_epg_generico(canais_bons, ids_cobertos)
    canais_genericos = raiz_generico.findall("channel")
    programas_genericos = raiz_generico.findall("programme")
    for elem in raiz_generico:
        raiz_combinada.append(elem)

    if canais_genericos:
        _emit(c_amarelo(f"Preenchimento genérico: {len(canais_genericos)} canais sem EPG real "
                        f"({len(programas_genericos)} blocos gerados, 'Em direto: <nome>')."),
              cfg, log_fn)

    if not sucesso_algum and not canais_genericos:
        _emit(c_vermelho("Nenhuma fonte de EPG e nenhum canal para preencher genericamente."),
              cfg, log_fn)
        return False

    arvore = ET.ElementTree(raiz_combinada)
    ET.indent(arvore, space="  ")
    arvore.write(XMLTV_FINAL_FILE, encoding="UTF-8", xml_declaration=True)

    _emit(c_verde(f"EPG atualizado: {total_canais} canais reais + {len(canais_genericos)} genéricos "
                  f"({total_programas} programas reais + {len(programas_genericos)} blocos), "
                  f"de {len(urls_epg)} fonte(s) real(is)."), cfg, log_fn)
    return True


# ==========================
# CARREGAR TODAS AS LISTAS
# ==========================

def _emit(msg, cfg, log_fn):
    """Envia uma mensagem de log para o callback da UI, se existir, senão usa print()."""
    if log_fn:
        log_fn(msg)
    else:
        log(msg, cfg.get("silent", False))


def filtrar_excluidos(canais):
    """Remove canais cujo URL esteja na lista de excluídos -- usado em
    qualquer sítio que vá buscar canais de novo às listas de origem, para
    que um canal apagado (Dashboard) nunca volte sozinho num reprocessamento."""
    excluidos = load_json(CANAIS_EXCLUIDOS_FILE, [])
    if not excluidos:
        return canais
    urls_excluidas = {c["url"] for c in excluidos}
    return [c for c in canais if c["url"] not in urls_excluidas]


def carregar_todos_os_canais(cfg, log_fn=None):
    listas = load_listas()
    if not listas:
        _emit(c_vermelho("Não há listas guardadas."), cfg, log_fn)
        return []

    todos = []
    _emit(c_azul("A carregar listas..."), cfg, log_fn)

    for idx, l in enumerate(listas, start=1):
        url = l["url"]
        try:
            canais = obter_canais_da_lista(l, idx, cfg, log_fn)
            _emit(c_verde(f"Lista carregada: {url} ({len(canais)} canais)"), cfg, log_fn)
            todos.extend(canais)
        except Exception as e:
            _emit(c_vermelho(f"Falha ao carregar {url}: {e}"), cfg, log_fn)

    antes = len(todos)
    todos = filtrar_excluidos(todos)
    if antes != len(todos):
        _emit(c_amarelo(f"{antes - len(todos)} canal(is) excluído(s) manualmente, ignorado(s)."), cfg, log_fn)

    _emit(c_amarelo(f"Total de canais encontrados: {len(todos)}"), cfg, log_fn)
    return todos

# ==========================
# TESTAR STREAM (500 ms de imagem real)
# ==========================

def testar_stream(url, timeout, debug=False, headers=None):
    inicio = time.time()
    try:
        headers = headers or {"User-Agent": USER_AGENT_M3U}
        r = requests.get(url, stream=True, timeout=timeout, headers=headers)
        if r.status_code != 200:
            return False, None

        for chunk in r.iter_content(chunk_size=1024):
            if chunk:
                elapsed_ms = (time.time() - inicio) * 1000
                if elapsed_ms >= 500:  # 500 ms de dados de stream
                    return True, elapsed_ms / 1000.0
                if elapsed_ms > 1000:  # limite de segurança
                    return False, None

        return False, None

    except Exception as e:
        debug_log(f"Erro ao testar {url}: {e}", debug)
        return False, None

# ==========================
# PROCESSAR CANAIS (TESTES + DEDUPLICAÇÃO + PROGRESSO)
# ==========================

def processar_canais(canais, cfg, modo="todos", log_fn=None, progress_fn=None):
    silent = cfg["silent"]
    debug = cfg["debug"]
    timeout = cfg["timeout"]
    threads = cfg["threads"]

    if modo == "antigos":
        canais = load_json(CANAIS_BONS_FILE, [])
        if not canais:
            _emit(c_vermelho("Não há canais bons guardados para health check."), cfg, log_fn)
            return [], []

    total = len(canais)
    if total == 0:
        _emit(c_vermelho("Não há canais para testar."), cfg, log_fn)
        return [], []

    _emit(c_azul(f"A testar streams ({total} canais, {threads} threads)..."), cfg, log_fn)
    if progress_fn:
        progress_fn(0)

    resultados = []
    sucessos = 0
    falhas = 0
    testados = 0
    lock = threading.Lock()

    listas_cfg = load_listas()
    indices_vpn = {i for i, l in enumerate(listas_cfg, start=1) if l.get("precisa_vpn")}

    def worker(idx):
        nonlocal sucessos, falhas, testados
        canal = canais[idx]
        if canal.get("lista_origem") in indices_vpn:
            ok, lat = True, None  # presumido bom -- esta lista só funciona com VPN ligada
        else:
            ok, lat = testar_stream(canal["url"], timeout, debug, _headers_canal(canal))
        canal["latencia"] = lat if ok else 9999

        with lock:
            testados += 1
            if ok:
                sucessos += 1
            else:
                falhas += 1

            percent = int((testados / total) * 100)
            if progress_fn:
                progress_fn(percent)

            if testados % 10 == 0 or testados == total:
                _emit(
                    f"Testados: {testados} / {total} ({percent}%) | Sucessos: {sucessos} | Falhas: {falhas}",
                    cfg, log_fn
                )

        return ok, canal

    with ThreadPoolExecutor(max_workers=threads) as executor:
        resultados = list(executor.map(worker, range(total)))

    canais_bons = [c for ok, c in resultados if ok]
    canais_mortos = [c for ok, c in resultados if not ok]

    canais_bons = deduplicar_canais(canais_bons, cfg)

    # Preserva o estado de canais já conhecidos de antes -- ativo (checkbox),
    # favorito, e género/idioma definidos manualmente -- mesmo num
    # reprocessamento completo. TEM de ser feito ANTES de
    # aplicar_group_title_por_lista, senão essa função nunca vê os campos
    # manuais (só existiriam depois).
    anteriores = {c["url"]: c for c in load_json(CANAIS_BONS_FILE, [])}
    for c in canais_bons:
        anterior = anteriores.get(c["url"])
        c["ativo"] = anterior.get("ativo", True) if anterior else True
        if anterior and anterior.get("favorito"):
            c["favorito"] = anterior["favorito"]
        if anterior and anterior.get("genero_manual"):
            c["genero_manual"] = anterior["genero_manual"]
        if anterior and anterior.get("idioma_manual"):
            c["idioma_manual"] = anterior["idioma_manual"]

    canais_bons = aplicar_group_title_por_lista(canais_bons)

    # Ordena por nome -- o Jellyfin mostra sempre os canais por ordem alfabética
    # (não tem opção para mudar isso), por isso pomos o nosso lado a bater certo
    # com o dele, em vez de tentar forçar o Jellyfin a seguir a nossa ordem.
    canais_bons = ordenar_canais_por_nome(canais_bons)

    save_json(CANAIS_BONS_FILE, canais_bons)
    save_json(CANAIS_MORTOS_FILE, canais_mortos)
    escrever_m3u_final(canais_bons)

    if modo == "todos":
        # Um "Reprocessar tudo" testa mesmo tudo -- nenhuma lista deve continuar
        # marcada como "não testada" depois disto, ou o "Testar listas novas"
        # vai voltar a testar tudo do zero na próxima vez, sem necessidade.
        listas = load_listas()
        for l in listas:
            l["testada"] = True
        save_listas(listas)

    with open(RELATORIO_FILE, "w", encoding="utf-8") as f:
        f.write("CANAIS MORTOS:\n\n")
        for c in canais_mortos:
            if c["extinf"]:
                f.write(c["extinf"] + "\n")
            f.write(c["url"] + "\n\n")

    if cfg["xmltv_enabled"] and not os.path.exists(XMLTV_FINAL_FILE):
        with open(XMLTV_FINAL_FILE, "w", encoding="utf-8") as f:
            f.write('<?xml version="1.0" encoding="UTF-8"?>\n<tv></tv>\n')

    _emit(c_verde("Processamento concluído."), cfg, log_fn)
    _emit(f"Canais bons: {len(canais_bons)}", cfg, log_fn)
    _emit(f"Canais mortos: {len(canais_mortos)}", cfg, log_fn)
    emitir_resumo_por_lista(canais_bons, canais_mortos, cfg, log_fn)

    return canais_bons, canais_mortos

# ==========================
# ATIVAR / DESATIVAR / APAGAR CANAIS
# ==========================

def ordenar_canais_por_nome(canais):
    """Ordena primeiro pela lista de origem (pela ordem em que foram
    adicionadas: Lista 1, Lista 2...), depois por nome dentro de cada lista.
    Dentro do Jellyfin (Categories), cada lista fica separada; sem filtro,
    a vista geral fica por lista, não puramente alfabética global."""
    def chave(c):
        extinf = c.get("extinf") or ""
        nome = extinf.split(",", 1)[1].strip() if "," in extinf else extinf
        origem = c.get("lista_origem") or 9999  # sem origem conhecida -> fica no fim
        return (origem, nome.lower())
    return sorted(canais, key=chave)


PALAVRAS_GENERO = {
    "Animação": ["cartoon", "disney", "nick jr", "nickelodeon", "boomerang", "anime", "kids", "infantil"],
    "Notícias": ["news", "noticias", "notícias", "cnn", "euronews", "journal", "jornal", "bloomberg"],
    "Filmes": ["movie", "movies", "cinema", "hbo", "filme", "filmes"],
    "Séries": ["series", "séries", "amc", "fx ", "axn"],
    "Música": ["music", "música", "mtv", "vh1"],
    "Documentários": ["discovery", "national geographic", "natgeo", "documentary", "documentário", "history channel"],
}

# Traduz/normaliza nomes de género comuns (inglês, espanhol, ou variações)
# para um único nome em português -- sem isto, "Animation" e "Animação"
# (ou "KIDS" e "Kids") ficavam como abas separadas, sem necessidade.
GENERO_TRADUCAO = {
    "animation": "Animação", "cartoon": "Animação", "cartoons": "Animação",
    "kids": "Animação", "infantil": "Animação", "children": "Animação", "animacion": "Animação",
    "movie": "Filmes", "movies": "Filmes", "film": "Filmes", "films": "Filmes",
    "cinema": "Filmes", "peliculas": "Filmes", "pelicula": "Filmes",
    "sport": "Desporto", "sports": "Desporto", "deporte": "Desporto", "deportes": "Desporto",
    "news": "Notícias", "noticias": "Notícias", "noticia": "Notícias",
    "music": "Música", "musica": "Música", "musique": "Música",
    "documentary": "Documentários", "documentaries": "Documentários", "documentario": "Documentários",
    "entertainment": "Entretenimento", "entretenimiento": "Entretenimento", "divertissements": "Entretenimento",
    "comedy": "Comédia", "comedia": "Comédia",
    "culture": "Cultura", "cultura": "Cultura",
    "education": "Educação", "educacion": "Educação",
    "cooking": "Cozinha", "food": "Cozinha", "comida": "Cozinha", "gastronomia": "Cozinha",
    "family": "Família", "familia": "Família",
    "business": "Negócios", "negocios": "Negócios",
    "religion": "Religião", "religious": "Religião", "religioso": "Religião",
    "crime": "Crime",
    "classic": "Clássicos", "classics": "Clássicos", "clasico": "Clássicos", "clasicos": "Clássicos",
    "horror": "Terror", "terror": "Terror",
    "general": "Geral", "radio": "Rádios", "radios": "Rádios",
    "lifestyle": "Lifestyle", "fashion": "Moda", "moda": "Moda",
    "western": "Filmes", "westerns": "Filmes",
}

GRUPOS_GENERICOS = {"", "undefined", "tv"}  # pouco informativos -- tenta classificar melhor antes de aceitar


def normalizar_genero(valor):
    """Aplica a tradução conhecida (ex: "Animation" -> "Animação"), sem
    distinguir maiúsculas/minúsculas. Primeiro tenta correspondência exata;
    se não encontrar, procura por uma palavra conhecida DENTRO do texto --
    cobre casos como "Music • MTV" (teria "music" lá dentro) ou nomes com
    marca/decoração à mistura. Sem nenhuma correspondência, devolve o valor
    tal como veio (só com espaços extra removidos)."""
    if not valor:
        return valor
    texto = valor.strip().lower()
    if texto in GENERO_TRADUCAO:
        return GENERO_TRADUCAO[texto]
    for chave, traducao in GENERO_TRADUCAO.items():
        if chave in texto:
            return traducao
    return valor.strip()

# Países e idiomas que algumas listas usam no group-title em vez de género
# (ex: agrupam por "Indonesia" ou "USA", não por "Sports"/"Movies"). Sem isto,
# o nosso código aceitava isso como se fosse um género válido.
PAISES_E_IDIOMAS_NAO_GENERO = {
    # países (inglês -- convenção mais comum em listas IPTV)
    "usa", "us", "united states", "uk", "united kingdom", "canada", "australia",
    "brazil", "brasil", "portugal", "spain", "espana", "españa", "france", "germany",
    "italy", "italia", "netherlands", "belgium", "poland", "russia", "turkey",
    "greece", "sweden", "norway", "denmark", "finland", "ireland", "austria",
    "switzerland", "mexico", "méxico", "argentina", "chile", "colombia", "peru", "perú",
    "venezuela", "ecuador", "bolivia", "paraguay", "uruguay", "indonesia", "malaysia",
    "philippines", "thailand", "vietnam", "india", "pakistan", "bangladesh",
    "china", "japan", "korea", "south korea", "north korea", "taiwan", "hong kong",
    "singapore", "saudi arabia", "uae", "united arab emirates", "qatar", "kuwait",
    "egypt", "morocco", "algeria", "tunisia", "nigeria", "kenya", "south africa",
    "israel", "iran", "iraq", "afghanistan", "ukraine", "romania", "bulgaria",
    "hungary", "czech republic", "slovakia", "croatia", "serbia", "albania",
    "bosnia", "macedonia", "kosovo", "montenegro", "slovenia", "lithuania",
    "latvia", "estonia", "belarus", "georgia", "armenia", "azerbaijan",
    "kazakhstan", "uzbekistan", "new zealand", "fiji", "myanmar", "cambodia",
    "laos", "sri lanka", "nepal", "mongolia", "cuba", "jamaica", "panama",
    "costa rica", "guatemala", "honduras", "el salvador", "nicaragua",
    "dominican republic", "puerto rico", "angola", "mozambique", "cabo verde",
    "moçambique", "cabo-verde", "guiné-bissau", "guine-bissau",
    "bosnia and herzegovina", "faroe islands", "greenland", "iceland",
    "luxembourg", "malta", "cyprus", "andorra", "monaco", "liechtenstein",
    "san marino", "vatican", "gibraltar", "isle of man", "jersey", "guernsey",
    # cidades grandes que aparecem por vezes como group-title em vez de género
    "adelaide", "brisbane", "sydney", "melbourne", "perth", "auckland",
    "wellington", "toronto", "vancouver", "montreal", "london", "manchester",
    # idiomas
    "english", "spanish", "portuguese", "português", "french", "german", "italian",
    "arabic", "hindi", "mandarin", "cantonese", "japanese", "korean",
    "russian", "turkish", "polish", "dutch", "greek", "swedish", "norwegian",
    "danish", "finnish", "hebrew", "persian", "urdu", "bengali", "tamil",
    "vietnamese", "thai", "indonesian", "malay", "tagalog", "filipino",
}

# Idioma principal de cada país (código no fim do tvg-id, ex: "Canale5.it").
# Países com várias línguas ficam com a mais falada; qualquer canal pode ser
# corrigido à mão (idioma_manual). Código de idioma = ISO 639-1 em maiúsculas,
# com duas exceções para evitar confusão com países: "UA" (ucraniano) e "BY"
# (bielorrusso). Países que não estejam aqui ficam em "Outros".
_IDIOMA_PAISES = {
    "PT": "pt br ao mz cv gw st tl",
    "EN": "us uk gb au ca ie nz za ng ke sg gh ug tz zw mt jm",
    "ES": "es mx ar co cl pe ve uy py bo ec do gt hn sv ni cr pa pr cu gq",
    "FR": "fr lu mc sn ci cm ml bf ne td cd cg ga ht mg",
    "IT": "it sm va",
    "DE": "de at ch li",
    "NL": "nl be sr",
    "SV": "se", "NO": "no", "DA": "dk", "FI": "fi", "IS": "is",
    "PL": "pl", "RU": "ru", "TR": "tr", "EL": "gr cy", "RO": "ro md",
    "CS": "cz", "SK": "sk", "HU": "hu", "BG": "bg", "HR": "hr", "SR": "rs me",
    "BS": "ba", "SL": "si", "SQ": "al xk", "MK": "mk", "LT": "lt", "LV": "lv",
    "ET": "ee", "UA": "ua", "BY": "by", "KA": "ge", "HY": "am", "AZ": "az", "KK": "kz",
    "ID": "id", "MS": "my bn", "TL": "ph", "TH": "th", "VI": "vn",
    "HI": "in", "UR": "pk", "BN": "bd",
    "ZH": "cn tw hk mo", "JA": "jp", "KO": "kr",
    "AR": "sa ae qa eg ma kw om bh ye dz tn ly sd iq jo lb sy ps",
    "HE": "il", "FA": "ir",
}
IDIOMA_POR_PAIS = {pais: idioma for idioma, paises in _IDIOMA_PAISES.items()
                   for pais in paises.split()}
IDIOMAS_CONHECIDOS = sorted(_IDIOMA_PAISES.keys())

# (mantidos por compatibilidade -- derivados da tabela acima)
PAISES_PT = {p for p, i in IDIOMA_POR_PAIS.items() if i == "PT"}
PAISES_EN = {p for p, i in IDIOMA_POR_PAIS.items() if i == "EN"}
PAISES_ES = {p for p, i in IDIOMA_POR_PAIS.items() if i == "ES"}

# Nomes legíveis para o código de país do tvg-id -- usado só para mostrar
# (ex: na tabela, "de que país vem este canal"), não para classificação.
NOMES_PAISES = {
    "pt": "Portugal", "br": "Brasil",
    "us": "EUA", "uk": "Reino Unido", "gb": "Reino Unido", "au": "Austrália",
    "ca": "Canadá", "ie": "Irlanda", "nz": "Nova Zelândia", "za": "África do Sul",
    "es": "Espanha", "mx": "México", "ar": "Argentina", "co": "Colômbia",
    "cl": "Chile", "pe": "Peru", "ve": "Venezuela", "uy": "Uruguai", "py": "Paraguai",
    "bo": "Bolívia", "ec": "Equador", "do": "Rep. Dominicana", "gt": "Guatemala",
    "hn": "Honduras", "sv": "El Salvador", "ni": "Nicarágua", "cr": "Costa Rica",
    "pa": "Panamá", "pr": "Porto Rico", "cu": "Cuba",
    "fr": "França", "de": "Alemanha", "it": "Itália", "nl": "Holanda",
    "be": "Bélgica", "ch": "Suíça", "at": "Áustria", "se": "Suécia",
    "no": "Noruega", "dk": "Dinamarca", "fi": "Finlândia", "pl": "Polónia",
    "ru": "Rússia", "tr": "Turquia", "gr": "Grécia", "ro": "Roménia",
    "id": "Indonésia", "my": "Malásia", "ph": "Filipinas", "th": "Tailândia",
    "vn": "Vietname", "in": "Índia", "pk": "Paquistão", "cn": "China",
    "jp": "Japão", "kr": "Coreia do Sul", "tw": "Taiwan", "hk": "Hong Kong",
    "sg": "Singapura", "sa": "Arábia Saudita", "ae": "Emirados Árabes",
    "qa": "Catar", "eg": "Egito", "ma": "Marrocos", "ng": "Nigéria",
    "ke": "Quénia", "il": "Israel", "ua": "Ucrânia",
    "ao": "Angola", "mz": "Moçambique", "cv": "Cabo Verde",
}


def detetar_pais(extinf):
    """Extrai o país a partir do código no tvg-id (ex: "Nome.au" ->
    "Austrália") -- ajuda a identificar canais que só funcionam com VPN
    ligada a essa região, mesmo que já tenham sido confirmados como "vivos"
    sem ela (o teste pode ter corrido em momento em que a VPN estava ligada,
    ou a deteção do servidor variar)."""
    m = re.search(r'tvg-id="([^"]*)"', extinf or "")
    if not m or not m.group(1):
        return ""
    base = m.group(1).split("@")[0]
    if "." not in base:
        return ""
    codigo = base.rsplit(".", 1)[1].lower()
    if not codigo:
        return ""
    return NOMES_PAISES.get(codigo, codigo.upper())


def detetar_idioma(extinf):
    """Deteta o idioma a partir do código de país no tvg-id (ex: "Nome.pt",
    "Nome.it@SD") usando IDIOMA_POR_PAIS. Sem tvg-id ou com país desconhecido,
    cai em "Outros"."""
    m = re.search(r'tvg-id="([^"]*)"', extinf or "")
    if not m or not m.group(1):
        return "Outros"
    base = m.group(1).split("@")[0]  # remove sufixo de qualidade/variante, se existir
    if "." not in base:
        return "Outros"
    pais = base.rsplit(".", 1)[1].lower()
    return IDIOMA_POR_PAIS.get(pais, "Outros")


def idioma_efetivo(canal):
    """Idioma a mostrar/usar -- se tiver sido definido manualmente (override
    que sobrevive a reprocessamentos), usa esse; senão deteta
    automaticamente pelo tvg-id, como sempre."""
    manual = canal.get("idioma_manual")
    if manual:
        return manual
    return detetar_idioma(canal.get("extinf", ""))


def definir_idioma_canal(url, novo_idioma):
    """Define manualmente o idioma de um canal -- fica guardado num campo
    próprio (idioma_manual) que sobrevive a reprocessamentos, ao contrário
    de só mudar o group-title (que seria recalculado e perdido no
    próximo "Reprocessar tudo")."""
    canais_bons = load_json(CANAIS_BONS_FILE, [])
    canal = next((c for c in canais_bons if c["url"] == url), None)
    if not canal:
        return False

    novo_idioma = (novo_idioma or "").strip() or "Outros"
    canal["idioma_manual"] = novo_idioma

    genero = detetar_genero(canal.get("extinf", "")) or GENERO_OUTROS
    nova_etiqueta = f"{genero} ({novo_idioma})"
    extinf = re.sub(r'\s*group-title="[^"]*"', "", canal.get("extinf", "") or "")
    if "#EXTINF" in extinf:
        extinf = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 group-title="{nova_etiqueta}"', 1)
    canal["extinf"] = extinf

    save_json(CANAIS_BONS_FILE, canais_bons)
    escrever_m3u_final(canais_bons)
    return True


_SUFIXOS_IDIOMA_RE = re.compile(r'(?:\s*\([A-Za-z]{1,10}\))+\s*$')


def tirar_sufixos_idioma(texto):
    """Tira TODOS os "(XX)" no fim de um group-title (ex: "Cozinha (SV) (SV)"
    -> "Cozinha"). Um só não chegava: a etiqueta de idioma era acrescentada
    de novo a cada passagem por aplicar_group_title_por_lista, e géneros sem
    tradução conhecida (ex: "Cozinha", "Adultos") acumulavam "(SV) (SV)..."."""
    return _SUFIXOS_IDIOMA_RE.sub("", texto or "").strip()


def detetar_genero(extinf):
    """Extrai só a parte do género do group-title já etiquetado por
    aplicar_group_title_por_lista (ex: "Sports (PT)" -> "Sports"). Se ainda
    não tiver sido reprocessado com a etiqueta nova, devolve o que houver."""
    m = re.search(r'group-title="([^"]*)"', extinf or "")
    if not m or not m.group(1):
        return ""
    return tirar_sufixos_idioma(m.group(1)) or ""


def definir_genero_canal(url, novo_genero):
    """Define manualmente o género de um canal -- fica guardado num campo
    próprio (genero_manual) que sobrevive a reprocessamentos."""
    canais_bons = load_json(CANAIS_BONS_FILE, [])
    canal = next((c for c in canais_bons if c["url"] == url), None)
    if not canal:
        return False

    novo_genero = normalizar_genero((novo_genero or "").strip()) or GENERO_OUTROS
    canal["genero_manual"] = novo_genero

    idioma = idioma_efetivo(canal)
    nova_etiqueta = f"{novo_genero} ({idioma})"

    extinf = re.sub(r'\s*group-title="[^"]*"', "", canal.get("extinf", "") or "")
    if "#EXTINF" in extinf:
        extinf = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 group-title="{nova_etiqueta}"', 1)
    canal["extinf"] = extinf

    save_json(CANAIS_BONS_FILE, canais_bons)
    escrever_m3u_final(canais_bons)
    return novo_genero


def definir_genero_varios_canais(urls, novo_genero):
    """Define o mesmo género para vários canais de uma vez -- 1 leitura +
    1 escrita no total, em vez de repetir por canal (evita travar a UI
    quando selecionas muitos)."""
    novo_genero = normalizar_genero((novo_genero or "").strip()) or GENERO_OUTROS
    urls = set(urls)
    canais_bons = load_json(CANAIS_BONS_FILE, [])
    alterados = 0
    for c in canais_bons:
        if c["url"] in urls:
            c["genero_manual"] = novo_genero
            idioma = idioma_efetivo(c)
            nova_etiqueta = f"{novo_genero} ({idioma})"
            extinf = re.sub(r'\s*group-title="[^"]*"', "", c.get("extinf", "") or "")
            if "#EXTINF" in extinf:
                extinf = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 group-title="{nova_etiqueta}"', 1)
            c["extinf"] = extinf
            alterados += 1
    if alterados:
        save_json(CANAIS_BONS_FILE, canais_bons)
        escrever_m3u_final(canais_bons)
    return novo_genero if alterados else False


def definir_idioma_varios_canais(urls, novo_idioma):
    """Define o mesmo idioma para vários canais de uma vez (mesma lógica
    de lote que definir_genero_varios_canais)."""
    novo_idioma = (novo_idioma or "").strip() or "Outros"
    urls = set(urls)
    canais_bons = load_json(CANAIS_BONS_FILE, [])
    alterados = 0
    for c in canais_bons:
        if c["url"] in urls:
            c["idioma_manual"] = novo_idioma
            genero = detetar_genero(c.get("extinf", "")) or GENERO_OUTROS
            nova_etiqueta = f"{genero} ({novo_idioma})"
            extinf = re.sub(r'\s*group-title="[^"]*"', "", c.get("extinf", "") or "")
            if "#EXTINF" in extinf:
                extinf = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 group-title="{nova_etiqueta}"', 1)
            c["extinf"] = extinf
            alterados += 1
    if alterados:
        save_json(CANAIS_BONS_FILE, canais_bons)
        escrever_m3u_final(canais_bons)
    return novo_idioma if alterados else False


def classificar_por_palavra_chave(nome_canal):
    """Tenta adivinhar o género pelo nome do canal, só usado quando a lista
    de origem não trouxe nada de jeito (ex: group-title genérico "TV")."""
    nome_lower = (nome_canal or "").lower()
    for genero, palavras in PALAVRAS_GENERO.items():
        if any(p in nome_lower for p in palavras):
            return genero
    return None


def aplicar_group_title_por_lista(canais):
    """Preserva o género/categoria que a própria lista de origem já traga
    (ex: "Sports", "Movies" -- é normal listas IPTV já viverem com isto).
    Se houver vários géneros separados por ';', fica só com o último (o
    mais específico -- ex: "Outdoor;Sports" -> "Sports"). Quando o
    group-title é genérico ou inexistente, tenta classificar por palavra-
    chave no nome do canal; se mesmo assim não conseguir, cai em "Outros".
    Em qualquer dos casos, acrescenta o idioma entre parênteses (ex:
    "Sports (PT)") -- usando o idioma definido manualmente, se existir,
    senão o detetado automaticamente pelo tvg-id."""
    for c in canais:
        if not c.get("extinf") or "#EXTINF" not in c["extinf"]:
            continue

        if c.get("genero_manual"):
            genero = c["genero_manual"]
        else:
            grupo_original = re.search(r'group-title="([^"]*)"', c["extinf"])
            valor_original = tirar_sufixos_idioma(grupo_original.group(1)) if grupo_original else ""
            candidato = valor_original.split(";")[-1].strip() if valor_original else ""

            if (valor_original and valor_original.lower() not in GRUPOS_GENERICOS
                    and candidato.lower() not in PAISES_E_IDIOMAS_NAO_GENERO):
                genero = normalizar_genero(candidato)
            else:
                nome_canal = c["extinf"].split(",", 1)[1].strip() if "," in c["extinf"] else ""
                genero = classificar_por_palavra_chave(nome_canal) or GENERO_OUTROS

        idioma = idioma_efetivo(c)
        nome_grupo = f"{genero} ({idioma})"

        extinf = re.sub(r'\s*group-title="[^"]*"', "", c["extinf"])
        c["extinf"] = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 group-title="{nome_grupo}"', 1)
    return canais


def ver_generos_excluidos_m3u():
    """Lista de géneros que o utilizador desmarcou para NÃO aparecerem na
    /m3u principal (ex: "Adultos"). Só afeta o lista_final.m3u -- os canais
    continuam na app e nos ficheiros por género."""
    return load_json(GENEROS_EXCLUIDOS_M3U_FILE, [])


def guardar_generos_excluidos_m3u(generos):
    """Grava a lista de géneros excluídos da /m3u principal."""
    save_json(GENEROS_EXCLUIDOS_M3U_FILE, list(generos))


def escrever_m3u_final(canais_bons):
    """Escreve o lista_final.m3u só com os canais marcados como ativos
    (checkbox desligado = continua na lista de bons, mas não é exportado).

    O group-title exportado tem SÓ o género (sem o idioma) -- internamente
    guardamos "Desporto (PT)"/"Desporto (ES)"/etc. para a app conseguir
    mostrar a coluna Idioma sem reprocessar nada, mas isso fazia leitores
    externos (TiviMate, etc.) tratarem cada idioma como um grupo à parte.
    Ao agrupar canais na nossa app (ex: juntar "Desporto ES"/"Desporto EN"
    em "Desporto"), o objetivo é que fiquem todos num grupo só lá fora,
    com o idioma só disponível para filtrar/ordenar -- por isso aqui
    reescrevemos o group-title para o género puro, e preservamos o idioma
    num atributo tvg-language (para apps que o leiam).

    Também exclui canais cujo género esteja na lista de géneros excluídos
    da M3U principal (ver ver_generos_excluidos_m3u) -- permite tirar, por
    ex., os canais "Adultos" da /m3u sem os apagar da app.

    O nome do canal exportado fica com o idioma à frente -- "[PT] TVI+" --
    sempre que o idioma é conhecido (não aparece para "Outros"). Isto é só
    uma transformação no momento de escrever o ficheiro -- não mexe no
    extinf guardado em canais_bons.json nem na lógica de deteção/edição de
    idioma; é só para facilitar a leitura em apps como o TiviMate, que só
    mostram o nome do canal, sem coluna de idioma à parte.

    Atribui tvg-chno sequencial (na nossa ordem) a cada canal -- por defeito
    o Jellyfin NÃO preserva a ordem de um ficheiro M3U; o tvg-chno é o
    mecanismo que ele respeita para numerar/ordenar canais.

    Acrescenta também #EXTVLCOPT:http-user-agent antes de cada URL --
    alguns servidores de origem rejeitam silenciosamente o User-Agent
    nativo do Kodi (sem erro visível, só falha o demuxer); isto resolve
    sem depender de encontrar essa definição na interface do Kodi."""
    generos_excluidos = set(ver_generos_excluidos_m3u())
    GRUPO_FAVORITOS = "! Favoritos"  # prefixo "!" garante que fica sempre antes de A-Z no TiviMate

    def _nome_canal(extinf):
        return extinf.split(",", 1)[1].strip() if extinf and "," in extinf else ""

    def _escrever_entrada(f, c, grupo, numero):
        extinf = c.get("extinf", "")
        if extinf:
            idioma = idioma_efetivo(c)
            extinf = re.sub(r'\s*tvg-chno="[^"]*"', "", extinf)
            extinf = re.sub(r'\s*tvg-language="[^"]*"', "", extinf)
            extinf = re.sub(r'\s*group-title="[^"]*"', f' group-title="{grupo}"', extinf)
            extinf = extinf.replace(
                "#EXTINF:-1", f'#EXTINF:-1 tvg-chno="{numero}" tvg-language="{idioma}"', 1)
            if idioma and idioma != "Outros" and "," in extinf:
                atributos, nome_canal = extinf.split(",", 1)
                extinf = f"{atributos},[{idioma}] {nome_canal}"
            f.write(extinf + "\n")
        for linha_opt in _linhas_opts_canal(c):
            f.write(linha_opt + "\n")
        f.write(c["url"] + "\n")
        return numero + 1

    # Canais ativos e não excluídos
    canais_ativos = [
        c for c in canais_bons
        if c.get("ativo", True) is not False
        and (not generos_excluidos or (detetar_genero(c.get("extinf", "")) or GENERO_OUTROS) not in generos_excluidos)
    ]

    favoritos = [c for c in canais_ativos if c.get("favorito")]
    favoritos_por_nome = sorted(favoritos, key=lambda c: _nome_canal(c.get("extinf", "")).lower())

    def chave_ordem(c):
        genero = detetar_genero(c.get("extinf", "")) or GENERO_OUTROS
        nome = _nome_canal(c.get("extinf", ""))
        return (genero == GENERO_OUTROS, genero.lower(), nome.lower())

    canais_ordenados = sorted(canais_ativos, key=chave_ordem)

    numero = 1
    with open(M3U_FINAL_FILE, "w", encoding="utf-8") as f:
        f.write("#EXTM3U\n")
        # Bloco "! Favoritos" no topo -- aparece antes de A-Z no TiviMate
        for c in favoritos_por_nome:
            numero = _escrever_entrada(f, c, GRUPO_FAVORITOS, numero)
        # Todos os canais por género (incluindo favoritos no seu género normal)
        for c in canais_ordenados:
            genero = detetar_genero(c.get("extinf", "")) or GENERO_OUTROS
            numero = _escrever_entrada(f, c, genero, numero)


def nome_seguro_para_ficheiro(nome):
    """Converte um nome de género num nome de ficheiro seguro (sem acentos,
    espaços ou caracteres especiais) -- determinístico, para o servidor
    poder recalcular o mesmo nome a partir do género no URL, sem precisar
    de guardar um mapa à parte."""
    sem_acentos = (nome.replace("á", "a").replace("à", "a").replace("ã", "a").replace("â", "a")
                   .replace("é", "e").replace("ê", "e").replace("í", "i").replace("ó", "o")
                   .replace("ô", "o").replace("õ", "o").replace("ú", "u").replace("ç", "c")
                   .replace("Á", "A").replace("À", "A").replace("Ã", "A").replace("Â", "A")
                   .replace("É", "E").replace("Ê", "E").replace("Í", "I").replace("Ó", "O")
                   .replace("Ô", "O").replace("Õ", "O").replace("Ú", "U").replace("Ç", "C"))
    return re.sub(r'[^a-zA-Z0-9_-]+', '_', sem_acentos).strip("_").lower() or "outros"


def gerar_m3u_por_genero(canais_bons, pasta=GENEROS_M3U_DIR):
    """Gera um .m3u por género (só com os canais ativos desse género),
    apagando primeiro os ficheiros antigos -- evita ficarem ficheiros de
    géneros que já não existem (ex: foram renomeados/fundidos entretanto).
    Grava também um pequeno ficheiro de metadados (_generos.json) com os
    nomes reais dos géneros, para a UI conseguir mostrar a lista e montar
    os links certos."""
    if os.path.exists(pasta):
        for ficheiro in os.listdir(pasta):
            caminho = os.path.join(pasta, ficheiro)
            if os.path.isfile(caminho):
                os.remove(caminho)
    else:
        os.makedirs(pasta)

    por_genero = {}
    for c in canais_bons:
        if c.get("ativo", True) is False:
            continue
        g = detetar_genero(c.get("extinf", "")) or GENERO_OUTROS
        por_genero.setdefault(g, []).append(c)

    for genero, canais in por_genero.items():
        nome_ficheiro = nome_seguro_para_ficheiro(genero) + ".m3u"
        caminho = os.path.join(pasta, nome_ficheiro)
        numero = 1
        with open(caminho, "w", encoding="utf-8") as f:
            f.write("#EXTM3U\n")
            for c in canais:
                extinf = c.get("extinf", "")
                if extinf:
                    idioma = idioma_efetivo(c)
                    extinf = re.sub(r'\s*tvg-chno="[^"]*"', "", extinf)
                    extinf = re.sub(r'\s*tvg-language="[^"]*"', "", extinf)
                    extinf = re.sub(r'\s*group-title="[^"]*"', f' group-title="{genero}"', extinf)
                    extinf = extinf.replace(
                        "#EXTINF:-1", f'#EXTINF:-1 tvg-chno="{numero}" tvg-language="{idioma}"', 1)
                    if idioma and idioma != "Outros" and "," in extinf:
                        atributos, nome_canal = extinf.split(",", 1)
                        extinf = f"{atributos},[{idioma}] {nome_canal}"
                    f.write(extinf + "\n")
                for linha_opt in _linhas_opts_canal(c):
                    f.write(linha_opt + "\n")
                f.write(c["url"] + "\n")
                numero += 1

    save_json(GENEROS_META_FILE, sorted(por_genero.keys()))
    return {g: len(lst) for g, lst in por_genero.items()}


def ver_generos_disponiveis():
    """Lê o ficheiro de metadados dos géneros já gerados -- usado pela UI
    para mostrar a lista com os links certos, sem ter de recalcular nada."""
    return load_json(GENEROS_META_FILE, [])


def regenerar_m3u(log_fn=None):
    """Reescreve o lista_final.m3u a partir do canais_bons.json já em disco,
    SEM voltar a testar nada na rede -- útil depois de alterações que só
    afetam a escrita do ficheiro (ex: User-Agent, tvg-chno), sem precisares
    de correr "Reprocessar tudo"."""
    canais_bons = load_json(CANAIS_BONS_FILE, [])
    if not canais_bons:
        _emit(c_vermelho("Não há canais bons guardados para regenerar."), {"silent": False}, log_fn)
        return False
    escrever_m3u_final(canais_bons)
    ativos = sum(1 for c in canais_bons if c.get("ativo", True))
    _emit(c_verde(f"M3U regenerado ({ativos} canais ativos, sem voltar a testar nada)."),
          {"silent": False}, log_fn)
    return True


def definir_canal_ativo(url, ativo):
    """Liga/desliga um canal (checkbox) sem o remover -- fica fora do M3U
    exportado mas continua visível na lista de bons, podes reativar depois."""
    canais_bons = load_json(CANAIS_BONS_FILE, [])
    encontrado = False
    for c in canais_bons:
        if c["url"] == url:
            c["ativo"] = ativo
            encontrado = True
            break
    if not encontrado:
        return False
    save_json(CANAIS_BONS_FILE, canais_bons)
    escrever_m3u_final(canais_bons)
    return True


def definir_favorito_canal(url, favorito):
    """Marca/desmarca um canal como favorito -- continua a aparecer no
    género normal dele, e passa também a aparecer na aba "Favoritos"."""
    canais_bons = load_json(CANAIS_BONS_FILE, [])
    encontrado = False
    for c in canais_bons:
        if c["url"] == url:
            c["favorito"] = favorito
            encontrado = True
            break
    if not encontrado:
        return False
    save_json(CANAIS_BONS_FILE, canais_bons)
    return True


def remover_canal_morto(url):
    """Apaga definitivamente uma entrada da lista de canais mortos."""
    canais_mortos = load_json(CANAIS_MORTOS_FILE, [])
    novos = [c for c in canais_mortos if c["url"] != url]
    if len(novos) == len(canais_mortos):
        return False
    save_json(CANAIS_MORTOS_FILE, novos)
    return True


def remover_canais_mortos(urls):
    """Apaga várias entradas de uma vez -- 1 leitura + 1 escrita no total,
    em vez de uma leitura/escrita por canal (isso travava a UI com listas grandes)."""
    urls = set(urls)
    canais_mortos = load_json(CANAIS_MORTOS_FILE, [])
    novos = [c for c in canais_mortos if c["url"] not in urls]
    removidos = len(canais_mortos) - len(novos)
    if removidos:
        save_json(CANAIS_MORTOS_FILE, novos)
    return removidos


def apagar_canais_bons(urls):
    """Apaga vários canais bons de uma vez, e guarda-os na lista de
    excluídos -- ficam fora do Dashboard e de QUALQUER reprocessamento
    (não voltam sozinhos), até serem restaurados em "Canais Excluídos"."""
    urls = set(urls)
    canais_bons = load_json(CANAIS_BONS_FILE, [])
    apagados = [c for c in canais_bons if c["url"] in urls]
    novos = [c for c in canais_bons if c["url"] not in urls]
    removidos = len(canais_bons) - len(novos)
    if removidos:
        save_json(CANAIS_BONS_FILE, novos)
        escrever_m3u_final(novos)

        excluidos = load_json(CANAIS_EXCLUIDOS_FILE, [])
        urls_ja_excluidas = {c["url"] for c in excluidos}
        for c in apagados:
            if c["url"] not in urls_ja_excluidas:
                excluidos.append(c)
        save_json(CANAIS_EXCLUIDOS_FILE, excluidos)
    return removidos


def ver_excluidos():
    return load_json(CANAIS_EXCLUIDOS_FILE, [])


def restaurar_canais_excluidos(urls):
    """Remove canais da lista de excluídos -- no próximo reprocessamento
    (tudo, uma lista, ou listas novas), voltam a ser testados normalmente,
    como qualquer canal novo."""
    urls = set(urls)
    excluidos = load_json(CANAIS_EXCLUIDOS_FILE, [])
    novos = [c for c in excluidos if c["url"] not in urls]
    removidos = len(excluidos) - len(novos)
    if removidos:
        save_json(CANAIS_EXCLUIDOS_FILE, novos)
    return removidos


def exportar_lista_final(log_fn=None):
    """Copia o lista_final.m3u (e o XMLTV, se existir) para uma pasta
    exports/, com timestamp -- ficheiro pronto a enviar para outro servidor."""
    if not os.path.exists(M3U_FINAL_FILE):
        _emit(c_vermelho("Não existe lista_final.m3u para exportar. Corre um teste primeiro."),
              {"silent": False}, log_fn)
        return None

    pasta = "exports"
    os.makedirs(pasta, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")

    destino_m3u = os.path.join(pasta, f"lista_{ts}.m3u")
    shutil.copyfile(M3U_FINAL_FILE, destino_m3u)
    caminhos = [destino_m3u]

    if os.path.exists(XMLTV_FINAL_FILE):
        destino_xml = os.path.join(pasta, f"xmltv_{ts}.xml")
        shutil.copyfile(XMLTV_FINAL_FILE, destino_xml)
        caminhos.append(destino_xml)

    for c in caminhos:
        _emit(c_verde(f"Exportado: {os.path.abspath(c)}"), {"silent": False}, log_fn)

    return caminhos



# ==========================
# TESTAR SÓ LISTAS NOVAS (sem repetir tudo)
# ==========================

def testar_lote(canais, cfg, log_fn=None, progress_fn=None):
    """Testa uma lista de canais e devolve (bons, mortos), sem gravar nada e
    sem deduplicar contra o resto -- bloco reutilizável para testar só uma
    seleção (ex: canais de uma lista nova) em vez de repetir tudo.

    Canais de uma lista marcada como "precisa_vpn" NUNCA são testados --
    ficam sempre presumidos como bons, porque o teste corre sem a VPN ligada
    e por isso falharia sempre (dando um falso-morto)."""
    debug = cfg["debug"]
    timeout = cfg["timeout"]
    threads = cfg["threads"]

    total = len(canais)
    if total == 0:
        return [], []

    listas = load_listas()
    indices_vpn = {i for i, l in enumerate(listas, start=1) if l.get("precisa_vpn")}

    _emit(c_azul(f"A testar {total} canais..."), cfg, log_fn)
    if progress_fn:
        progress_fn(0)

    sucessos = 0
    falhas = 0
    testados = 0
    lock = threading.Lock()

    def worker(idx):
        nonlocal sucessos, falhas, testados
        canal = canais[idx]
        if canal.get("lista_origem") in indices_vpn:
            ok, lat = True, None  # presumido bom -- esta lista só funciona com VPN ligada
        else:
            ok, lat = testar_stream(canal["url"], timeout, debug, _headers_canal(canal))
        canal["latencia"] = lat if ok else 9999
        with lock:
            testados += 1
            if ok:
                sucessos += 1
            else:
                falhas += 1
            percent = int((testados / total) * 100)
            if progress_fn:
                progress_fn(percent)
            if testados % 10 == 0 or testados == total:
                _emit(
                    f"Testados: {testados} / {total} ({percent}%) | Sucessos: {sucessos} | Falhas: {falhas}",
                    cfg, log_fn
                )
        return ok, canal

    with ThreadPoolExecutor(max_workers=threads) as executor:
        resultados = list(executor.map(worker, range(total)))

    bons = [c for ok, c in resultados if ok]
    mortos = [c for ok, c in resultados if not ok]
    return bons, mortos


def reprocessar_uma_lista(indice, cfg, log_fn=None, progress_fn=None):
    """Reprocessa só UMA lista (índice 1-based) -- vai buscar, testa, e
    substitui só os canais dela no canais_bons.json/mortos.json, sem tocar
    nos canais das outras listas. Preserva ativo/género/idioma manuais dos
    canais que já existiam nesta lista, tal como o reprocessamento completo."""
    listas = load_listas()
    if not (1 <= indice <= len(listas)):
        _emit(c_vermelho(f"Lista {indice} não existe."), cfg, log_fn)
        return [], []

    l = listas[indice - 1]
    url = l["url"]
    try:
        canais_novos = obter_canais_da_lista(l, indice, cfg, log_fn)
        canais_novos = filtrar_excluidos(canais_novos)
        _emit(c_verde(f"Lista {indice} carregada: {url} ({len(canais_novos)} canais)"), cfg, log_fn)
    except Exception as e:
        _emit(c_vermelho(f"Falha ao carregar {url}: {e}"), cfg, log_fn)
        return [], []

    if not canais_novos:
        _emit(c_amarelo("A lista não trouxe nenhum canal."), cfg, log_fn)
        return [], []

    bons_existentes = load_json(CANAIS_BONS_FILE, [])
    mortos_existentes = load_json(CANAIS_MORTOS_FILE, [])
    bons_outras = [c for c in bons_existentes if c.get("lista_origem") != indice]
    mortos_outras = [c for c in mortos_existentes if c.get("lista_origem") != indice]
    anteriores = {c["url"]: c for c in bons_existentes if c.get("lista_origem") == indice}

    bons_novos, mortos_novos = testar_lote(canais_novos, cfg, log_fn=log_fn, progress_fn=progress_fn)
    bons_novos = deduplicar_canais(bons_novos, cfg)

    for c in bons_novos:
        anterior = anteriores.get(c["url"])
        c["ativo"] = anterior.get("ativo", True) if anterior else True
        if anterior and anterior.get("favorito"):
            c["favorito"] = anterior["favorito"]
        if anterior and anterior.get("genero_manual"):
            c["genero_manual"] = anterior["genero_manual"]
        if anterior and anterior.get("idioma_manual"):
            c["idioma_manual"] = anterior["idioma_manual"]

    bons_novos = aplicar_group_title_por_lista(bons_novos)

    canais_bons_final = ordenar_canais_por_nome(bons_outras + bons_novos)
    canais_mortos_final = mortos_outras + mortos_novos

    save_json(CANAIS_BONS_FILE, canais_bons_final)
    save_json(CANAIS_MORTOS_FILE, canais_mortos_final)
    escrever_m3u_final(canais_bons_final)

    listas[indice - 1]["testada"] = True
    save_listas(listas)

    _emit(c_verde(f"Lista {indice} reprocessada: {len(bons_novos)} bons, {len(mortos_novos)} mortos "
                  f"(restantes listas intocadas)."), cfg, log_fn)
    emitir_resumo_por_lista(bons_novos, mortos_novos, cfg, log_fn)
    return bons_novos, mortos_novos


def testar_listas_novas(cfg, log_fn=None, progress_fn=None):
    """Só testa canais de listas ainda não testadas (testada=False) e junta
    o resultado ao que já existe -- sem repetir o teste a tudo o resto."""
    listas = load_listas()
    pendentes = [l for l in listas if l.get("testada", True) is False]

    if not pendentes:
        _emit(c_amarelo("Não há listas novas para testar (todas já foram testadas antes)."),
              cfg, log_fn)
        return [], []

    _emit(c_azul(f"A carregar {len(pendentes)} lista(s) nova(s)..."), cfg, log_fn)
    canais_novos = []
    for idx, l in enumerate(listas, start=1):  # índice GLOBAL (posição real em listas.json)
        if l.get("testada", True) is not False:
            continue
        try:
            canais = obter_canais_da_lista(l, idx, cfg, log_fn)
            _emit(c_verde(f"Lista carregada: {l['url']} ({len(canais)} canais)"), cfg, log_fn)
            canais_novos.extend(canais)
        except Exception as e:
            _emit(c_vermelho(f"Falha ao carregar {l['url']}: {e}"), cfg, log_fn)

    if not canais_novos:
        _emit(c_vermelho("Nenhum canal encontrado nas listas novas."), cfg, log_fn)
        return [], []

    canais_novos = filtrar_excluidos(canais_novos)

    bons_novos, mortos_novos = testar_lote(canais_novos, cfg, log_fn=log_fn, progress_fn=progress_fn)

    bons_existentes = load_json(CANAIS_BONS_FILE, [])
    mortos_existentes = load_json(CANAIS_MORTOS_FILE, [])

    urls_bons_existentes = {c["url"] for c in bons_existentes}
    urls_mortos_existentes = {c["url"] for c in mortos_existentes}

    bons_novos = [c for c in bons_novos if c["url"] not in urls_bons_existentes]
    mortos_novos = [c for c in mortos_novos if c["url"] not in urls_mortos_existentes]

    todos_bons = deduplicar_canais(bons_existentes + bons_novos, cfg)
    todos_mortos = mortos_existentes + mortos_novos

    for c in todos_bons:
        c.setdefault("ativo", True)
    todos_bons = aplicar_group_title_por_lista(todos_bons)
    todos_bons = ordenar_canais_por_nome(todos_bons)

    save_json(CANAIS_BONS_FILE, todos_bons)
    save_json(CANAIS_MORTOS_FILE, todos_mortos)
    escrever_m3u_final(todos_bons)

    for l in listas:
        if l.get("testada", True) is False:
            l["testada"] = True
    save_listas(listas)

    _emit(c_verde("Listas novas testadas e juntas ao resto."), cfg, log_fn)
    _emit(f"Novos -- bons: {len(bons_novos)} | mortos: {len(mortos_novos)}", cfg, log_fn)
    _emit(f"Total -- bons: {len(todos_bons)} | mortos: {len(todos_mortos)}", cfg, log_fn)
    emitir_resumo_por_lista(todos_bons, todos_mortos, cfg, log_fn)

    return todos_bons, todos_mortos


# ==========================
# ORDENAR M3U
# ==========================

def ordenar_m3u(log_fn=None):
    if not os.path.exists(M3U_FINAL_FILE):
        _emit(c_vermelho("Não existe lista_final.m3u para ordenar."), {"silent": False}, log_fn)
        return

    with open(M3U_FINAL_FILE, "r", encoding="utf-8") as f:
        linhas = f.readlines()

    header = []
    entries = []
    current_extinf = None

    for linha in linhas:
        if linha.startswith("#EXTM3U"):
            header.append(linha)
        elif linha.startswith("#EXTINF"):
            current_extinf = linha
        elif linha.startswith("http"):
            entries.append((current_extinf, linha))

    def key_fn(entry):
        extinf, url = entry
        if extinf and "," in extinf:
            return extinf.split(",", 1)[1].strip().lower()
        return url.lower()

    entries.sort(key=key_fn)

    with open(M3U_FINAL_FILE, "w", encoding="utf-8") as f:
        for h in header:
            f.write(h)
        numero = 1
        for extinf, url in entries:
            if extinf:
                extinf = re.sub(r'\s*tvg-chno="[^"]*"', "", extinf.rstrip("\n"))
                extinf = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 tvg-chno="{numero}"', 1)
                f.write(extinf + "\n")
            f.write(url)
            numero += 1

    _emit(c_verde(f"M3U ordenada ({len(entries)} canais)."), {"silent": False}, log_fn)

# ==========================
# SERVIDOR LOCAL
# ==========================

class IPTVHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._responder(enviar_corpo=True)

    def do_HEAD(self):
        # Alguns clientes (ex: addons de IPTV) fazem sempre um HEAD antes do GET,
        # para verificar o recurso sem descarregar o conteúdo. Sem isto, o
        # BaseHTTPRequestHandler responde 501 "Unsupported method" -- inofensivo
        # para clientes tolerantes, mas pode fazer desistir os mais rígidos.
        self._responder(enviar_corpo=False)

    def _responder(self, enviar_corpo):
        if self.path == "/m3u":
            self._servir_ficheiro(M3U_FINAL_FILE, "application/vnd.apple.mpegurl",
                                  "lista_final.m3u nao encontrada", enviar_corpo)
        elif self.path == "/xmltv":
            self._servir_ficheiro(XMLTV_FINAL_FILE, "application/xml",
                                  "epg_final.xml nao encontrada", enviar_corpo)
        elif self.path.startswith("/m3u/genero/"):
            nome_genero = urllib.parse.unquote(self.path[len("/m3u/genero/"):])
            nome_ficheiro = nome_seguro_para_ficheiro(nome_genero) + ".m3u"
            caminho = os.path.join(GENEROS_M3U_DIR, nome_ficheiro)
            self._servir_ficheiro(caminho, "application/vnd.apple.mpegurl",
                                  f"genero '{nome_genero}' nao encontrado", enviar_corpo)
        elif self.path == "/m3u/favoritos":
            self._servir_favoritos(enviar_corpo)
        else:
            self.send_response(404)
            self.end_headers()
            if enviar_corpo:
                self.wfile.write(b"endpoint desconhecido")

    def _servir_favoritos(self, enviar_corpo):
        """Gera a M3U dos favoritos em tempo real a partir de canais_bons.json
        (filtrado por favorito=True) -- sem ficheiro intermédio, por isso
        reflete sempre o estado atual sem precisar de regenerar nada."""
        canais = [c for c in load_json(CANAIS_BONS_FILE, [])
                  if c.get("ativo", True) and c.get("favorito")]
        if not canais:
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.end_headers()
            if enviar_corpo:
                self.wfile.write(b"#EXTM3U\n")
            return

        linhas = ["#EXTM3U"]
        for i, c in enumerate(canais, start=1):
            extinf = c.get("extinf", "")
            if extinf:
                idioma = idioma_efetivo(c)
                extinf = re.sub(r'\s*tvg-chno="[^"]*"', "", extinf)
                extinf = re.sub(r'\s*tvg-language="[^"]*"', "", extinf)
                extinf = re.sub(r'\s*group-title="[^"]*"', ' group-title="! Favoritos"', extinf)
                extinf = extinf.replace(
                    "#EXTINF:-1", f'#EXTINF:-1 tvg-chno="{i}" tvg-language="{idioma}"', 1)
                if idioma and idioma != "Outros" and "," in extinf:
                    atributos, nome_canal = extinf.split(",", 1)
                    extinf = f"{atributos},[{idioma}] {nome_canal}"
                linhas.append(extinf)
            linhas.extend(_linhas_opts_canal(c))
            linhas.append(c["url"])

        data = "\n".join(linhas).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if enviar_corpo:
            self.wfile.write(data)

    def _servir_ficheiro(self, caminho, content_type, msg_erro, enviar_corpo):
        if not os.path.exists(caminho):
            self.send_response(404)
            self.end_headers()
            if enviar_corpo:
                self.wfile.write(msg_erro.encode())
            return
        with open(caminho, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if enviar_corpo:
            self.wfile.write(data)

def arrancar_servidor(status_fn=None):
    if not os.path.exists(M3U_FINAL_FILE):
        msg = "Não existe lista_final.m3u. Reprocessa ou testa canais primeiro."
        print(c_vermelho(msg))
        if status_fn:
            status_fn(msg, False)
        return

    server_address = ("", SERVER_PORT)
    httpd = HTTPServer(server_address, IPTVHandler)
    print(c_verde(f"Servidor IPTV local a correr em http://127.0.0.1:{SERVER_PORT}/m3u e /xmltv"))
    if status_fn:
        status_fn(f"Servidor a correr (porta {SERVER_PORT})", True)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor parado.")
        httpd.server_close()
    finally:
        if status_fn:
            status_fn("Servidor parado", False)

# ==========================
# LIMPAR CACHE
# ==========================

def limpar_saidas_servidas():
    """Apaga tudo o que o servidor serve a partir dos canais: a M3U final e
    os ficheiros por género. Usado quando já não há canais."""
    if os.path.exists(M3U_FINAL_FILE):
        os.remove(M3U_FINAL_FILE)
    if os.path.isdir(GENEROS_M3U_DIR):
        shutil.rmtree(GENEROS_M3U_DIR, ignore_errors=True)


def limpar_cache():
    """Apaga TUDO o que vem das listas: listas, canais bons/mortos/excluídos,
    favoritos e géneros manuais (vivem nos canais), M3U, ficheiros por género,
    XMLTV e relatório. Fica só a configuração (threads, timeout, proxies).
    Depois disto só se serve o que for inserido de novo nas listas."""
    for f in [LISTAS_FILE, CANAIS_BONS_FILE, CANAIS_MORTOS_FILE, CANAIS_EXCLUIDOS_FILE,
              GENEROS_EXCLUIDOS_M3U_FILE, POSICOES_FILE, M3U_FINAL_FILE, XMLTV_FINAL_FILE, RELATORIO_FILE]:
        if os.path.exists(f):
            os.remove(f)
    limpar_saidas_servidas()
    print(c_verde("Cache e ficheiros apagados."))


def reindexar_canais_listas(mapa):
    """Depois de remover listas em listas.json: `mapa` é {indice_antigo: indice_novo}
    (índices 1-based) das listas que ficaram. Os canais (bons, mortos e
    excluídos) das listas que desapareceram são apagados, e os restantes
    passam a apontar para o novo índice da sua lista (o lista_origem é a
    posição em listas.json, que muda quando se remove uma do meio).
    Regenera a M3U e os ficheiros por género para o servidor só servir o que
    ainda está nas listas. Devolve quantos canais bons foram apagados."""
    removidos_bons = 0
    for ficheiro in (CANAIS_BONS_FILE, CANAIS_MORTOS_FILE, CANAIS_EXCLUIDOS_FILE):
        if not os.path.exists(ficheiro):
            continue
        novos = []
        for ch in load_json(ficheiro, []):
            origem = ch.get("lista_origem")
            if origem is None:
                novos.append(ch)
            elif origem in mapa:
                ch["lista_origem"] = mapa[origem]
                novos.append(ch)
            elif ficheiro == CANAIS_BONS_FILE:
                removidos_bons += 1
        save_json(ficheiro, novos)

    bons = load_json(CANAIS_BONS_FILE, [])
    if bons:
        escrever_m3u_final(bons)
        gerar_m3u_por_genero(bons)
    else:
        limpar_saidas_servidas()
    return removidos_bons

# ==========================
# CONFIGURAÇÕES AVANÇADAS
# ==========================

def alterar_threads(cfg):
    print(f"Threads atuais: {cfg['threads']}")
    val = input("Novo número de threads: ").strip()
    try:
        n = int(val)
        if n <= 0:
            raise ValueError()
        cfg["threads"] = n
        save_config(cfg)
        print(c_verde(f"Threads atualizadas para {n}."))
    except:
        print(c_vermelho("Valor inválido."))

def alterar_timeout(cfg):
    print(f"Timeout atual: {cfg['timeout']}s")
    val = input("Novo timeout em segundos: ").strip()
    try:
        n = int(val)
        if n <= 0:
            raise ValueError()
        cfg["timeout"] = n
        save_config(cfg)
        print(c_verde(f"Timeout atualizado para {n}s."))
    except:
        print(c_vermelho("Valor inválido."))

def toggle_xmltv(cfg):
    cfg["xmltv_enabled"] = not cfg["xmltv_enabled"]
    save_config(cfg)
    estado = "ativado" if cfg["xmltv_enabled"] else "desativado"
    print(c_verde(f"XMLTV {estado}."))

def toggle_silent(cfg):
    cfg["silent"] = not cfg["silent"]
    save_config(cfg)
    estado = "ativado" if cfg["silent"] else "desativado"
    print(c_verde(f"Modo silencioso {estado}."))

def toggle_debug(cfg):
    cfg["debug"] = not cfg["debug"]
    save_config(cfg)
    estado = "ativado" if cfg["debug"] else "desativado"
    print(c_verde(f"Modo debug {estado}."))

# ==========================
# CONFIGURAR PRIORIDADE DE QUALIDADE
# ==========================

def configurar_prioridade(cfg):
    while True:
        print(c_azul("\n=== PRIORIDADE DE QUALIDADE ==="))
        print("Ordem atual:")
        for i, p in enumerate(cfg["prioridade"], start=1):
            print(f"{i}) {p}")

        print("\n1) Alterar ordem")
        print("2) Restaurar padrão")
        print("3) Voltar")

        op = input("Escolha: ").strip()

        if op == "1":
            nova = input("Nova ordem (ex: 4k,fullhd,hd,normal,sd): ").lower().strip()
            partes = [x.strip() for x in nova.split(",") if x.strip()]
            if partes:
                cfg["prioridade"] = partes
                save_config(cfg)
                print(c_verde("Prioridade atualizada."))
            else:
                print(c_vermelho("Formato inválido."))

        elif op == "2":
            cfg["prioridade"] = DEFAULT_PRIORIDADE
            save_config(cfg)
            print(c_verde("Prioridade restaurada."))

        elif op == "3":
            break

        else:
            print(c_vermelho("Opção inválida."))

# ==========================
# CLASSE IPTVCore (para UI)
# ==========================

class IPTVCore:
    def __init__(self):
        self.cfg = load_config()
        self.log_callback = None
        self.progress_callback = None
        self.status_callback = None

    def _log(self, msg):
        if self.log_callback:
            self.log_callback(msg)
        else:
            print(msg)

    def _progress(self, percent):
        if self.progress_callback:
            self.progress_callback(percent)

    def reprocessar_tudo(self):
        canais = carregar_todos_os_canais(self.cfg, log_fn=self._log)
        return processar_canais(canais, self.cfg, modo="todos",
                                 log_fn=self._log, progress_fn=self._progress)

    def testar_antigos(self, indices_listas=None):
        return testar_antigos_filtrado(self.cfg, log_fn=self._log, progress_fn=self._progress,
                                       indices_listas=indices_listas)

    def testar_novos(self):
        """Só testa listas ainda não testadas (ex: acabaste de adicionar uma URL nova)
        e junta o resultado ao que já existe -- não repete o teste a tudo."""
        return testar_listas_novas(self.cfg, log_fn=self._log, progress_fn=self._progress)

    def reprocessar_uma_lista(self, indice):
        return reprocessar_uma_lista(indice, self.cfg, log_fn=self._log, progress_fn=self._progress)

    def add_listas_multilinha(self, texto, texto_nomes=""):
        return add_listas_multilinha(texto, texto_nomes)

    def add_listas(self):
        return add_listas()

    def remover_listas(self):
        return remover_listas()

    def remover_lista_por_indice(self, idx):
        return remover_lista_por_indice(idx)

    def editar_lista_por_indice(self, idx, nome=None, epg_url=None):
        return editar_lista_por_indice(idx, nome, epg_url)

    def guardar_listas_completas(self, listas):
        return guardar_listas_completas(listas)

    def reindexar_canais_listas(self, mapa):
        return reindexar_canais_listas(mapa)

    def listar_ficheiros_pasta(self, url):
        return listar_ficheiros_pasta(url)

    def tipo_de_pasta(self, url):
        return tipo_de_pasta(url)

    def listar_ficheiros_pasta_github(self, url):
        return listar_ficheiros_pasta_github(url)

    def ver_listas(self):
        """Nota: não chama a função ver_listas() standalone de propósito --
        essa é a versão "modo terminal" e imprime sempre no ecrã (resquício
        da ferramenta de linha de comandos). Aqui só queremos os dados."""
        return load_listas()

    def ver_proxies(self):
        return ver_proxies()

    def guardar_proxies(self, lista):
        return guardar_proxies(lista)

    def testar_canal_com_lista_proxies(self, url_canal, url_lista_proxies):
        return testar_canal_com_lista_proxies(url_canal, url_lista_proxies, self.cfg,
                                              log_fn=self._log, progress_fn=self._progress)

    def exportar_listas(self):
        return exportar_listas()

    def importar_listas(self):
        return importar_listas()

    def ordenar_m3u(self):
        return ordenar_m3u(log_fn=self._log)

    def arrancar_servidor(self):
        return arrancar_servidor(status_fn=self.status_callback)

    def limpar_cache(self):
        return limpar_cache()

    def save_config(self):
        return save_config(self.cfg)

    def resumo_canais(self):
        return resumo_canais()

    def definir_canal_ativo(self, url, ativo):
        return definir_canal_ativo(url, ativo)

    def definir_favorito_canal(self, url, favorito):
        return definir_favorito_canal(url, favorito)

    def remover_canal_morto(self, url):
        return remover_canal_morto(url)

    def remover_canais_mortos(self, urls):
        return remover_canais_mortos(urls)

    def apagar_canais_bons(self, urls):
        return apagar_canais_bons(urls)

    def ver_excluidos(self):
        return ver_excluidos()

    def restaurar_canais_excluidos(self, urls):
        return restaurar_canais_excluidos(urls)

    def definir_genero_canal(self, url, novo_genero):
        return definir_genero_canal(url, novo_genero)

    def definir_genero_varios_canais(self, urls, novo_genero):
        return definir_genero_varios_canais(urls, novo_genero)

    def definir_idioma_canal(self, url, novo_idioma):
        return definir_idioma_canal(url, novo_idioma)

    def definir_idioma_varios_canais(self, urls, novo_idioma):
        return definir_idioma_varios_canais(urls, novo_idioma)

    def exportar_lista_final(self):
        return exportar_lista_final(log_fn=self._log)

    def regenerar_m3u(self):
        return regenerar_m3u(log_fn=self._log)

    def gerar_m3u_por_genero(self, canais_bons):
        return gerar_m3u_por_genero(canais_bons)

    def ver_generos_disponiveis(self):
        return ver_generos_disponiveis()

    def ver_generos_excluidos_m3u(self):
        return ver_generos_excluidos_m3u()

    def guardar_generos_excluidos_m3u(self, generos):
        return guardar_generos_excluidos_m3u(generos)

    def atualizar_epg(self):
        return atualizar_epg(self.cfg, log_fn=self._log)

    def alterar_threads(self):
        return alterar_threads(self.cfg)

    def alterar_timeout(self):
        return alterar_timeout(self.cfg)

    def toggle_xmltv(self):
        return toggle_xmltv(self.cfg)

    def toggle_silent(self):
        return toggle_silent(self.cfg)

    def toggle_debug(self):
        return toggle_debug(self.cfg)

    def configurar_prioridade(self):
        return configurar_prioridade(self.cfg)

# ==========================
# MENU PRINCIPAL (CLI)
# ==========================

def mostrar_menu():
    print(c_azul("\n=== SISTEMA IPTV AUTOMÁTICO ===\n"))
    print("1) Reprocessar tudo (limpar e testar todas as listas do zero)")
    print("2) Adicionar listas")
    print("3) Remover listas")
    print("4) Ver listas atuais")
    print("5) Testar apenas canais antigos (health check)")
    print("6) Testar apenas canais novos")
    print("7) Arrancar servidor local (M3U + XMLTV)")
    print("8) Limpar cache / reset total")
    print("")
    print("9) Alterar número de threads")
    print("10) Alterar timeout")
    print("11) Ativar/desativar XMLTV")
    print("12) Ordenar canais na M3U")
    print("13) Exportar listas")
    print("14) Importar listas")
    print("15) Modo silencioso")
    print("16) Modo debug")
    print("17) Configurar prioridade de qualidade")
    print("")
    print("0) Sair")

# ==========================
# MAIN CLI (continua a funcionar)
# ==========================

def main():
    cfg = load_config()

    while True:
        mostrar_menu()
        escolha = input("\nEscolha uma opção: ").strip()

        if escolha == "0":
            print("A sair...")
            break

        elif escolha == "1":
            canais = carregar_todos_os_canais(cfg)
            processar_canais(canais, cfg, modo="todos")

        elif escolha == "2":
            add_listas()

        elif escolha == "3":
            remover_listas()

        elif escolha == "4":
            ver_listas()

        elif escolha == "5":
            canais_bons = load_json(CANAIS_BONS_FILE, [])
            if not canais_bons:
                print(c_vermelho("Não há canais bons guardados para health check."))
            else:
                processar_canais(canais_bons, cfg, modo="antigos")

        elif escolha == "6":
            canais = carregar_todos_os_canais(cfg)
            processar_canais(canais, cfg, modo="novos")

        elif escolha == "7":
            arrancar_servidor()

        elif escolha == "8":
            limpar_cache()

        elif escolha == "9":
            alterar_threads(cfg)

        elif escolha == "10":
            alterar_timeout(cfg)

        elif escolha == "11":
            toggle_xmltv(cfg)

        elif escolha == "12":
            ordenar_m3u()

        elif escolha == "13":
            exportar_listas()

        elif escolha == "14":
            importar_listas()

        elif escolha == "15":
            toggle_silent(cfg)

        elif escolha == "16":
            toggle_debug(cfg)

        elif escolha == "17":
            configurar_prioridade(cfg)

        else:
            print(c_vermelho("Opção inválida."))

# ==========================
# EXECUTAR
# ==========================

if __name__ == "__main__":
    main()