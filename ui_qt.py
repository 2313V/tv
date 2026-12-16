"""
DEPENDÊNCIAS (pip install ...) -- manter esta lista atualizada sempre que
se adicionar uma biblioteca nova ao projeto:

    pip install PySide6        -- interface gráfica (obrigatório)
    pip install qtawesome      -- ícones vetoriais na barra lateral e na tabela
                                  (opcional -- sem isto, os ícones caem para
                                  texto simples: ✓/★/▶/etc.)
    pip install requests       -- usado pelo iptv_core.py para testar streams/listas
                                  (obrigatório)
    pip install python-vlc     -- painel de vídeo embutido (opcional --
                                  sem isto, o botão ▶ mostra um aviso a pedir
                                  para instalar)
    pip install pywin32        -- redimensionar a janela do VLC externo, no
                                  fullscreen (opcional)

Também precisa de estar instalado no sistema (não é pip):
    - VLC media player (https://www.videolan.org/) -- preview de canais

NOTA -- FASE 1 desta reescrita (Tkinter -> Qt):
Esta primeira fase entrega a estrutura geral da app (barra lateral, troca de
página, paleta/estilo) e a página "Por Género" 100% funcional (a que é
usada no dia a dia). As restantes páginas (Testes, Listas, Servidor,
Configurações, Canais Mortos, Canais Excluídos, Proxies) ainda mostram um
placeholder -- ficam para a Fase 2. O iptv_core.py não foi tocado.
"""

import re
import os
import json
import sys
import time
import threading
import urllib.parse
import subprocess

import requests

from PySide6.QtCore import (Qt, QAbstractTableModel, QModelIndex, QTimer, QRect, QPoint,
                            Signal, QObject, QThread)
from PySide6.QtGui import QColor, QFont, QPixmap
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QPushButton, QLineEdit,
    QComboBox, QCheckBox, QVBoxLayout, QHBoxLayout, QGridLayout, QStackedWidget,
    QTableView, QHeaderView, QAbstractItemView, QStyledItemDelegate, QButtonGroup,
    QMessageBox, QInputDialog, QPlainTextEdit, QProgressBar, QScrollArea, QSpinBox,
    QListWidget, QListWidgetItem,
    QDialog, QDialogButtonBox, QSlider, QStyle
)

try:
    import qtawesome as qta
    QTA_DISPONIVEL = True
except ImportError:
    QTA_DISPONIVEL = False

try:
    import vlc
    PYTHON_VLC_DISPONIVEL = True
except ImportError:
    PYTHON_VLC_DISPONIVEL = False

from iptv_core import (IPTVCore, detetar_qualidade, detetar_genero, idioma_efetivo,
                       carregar_epg_index, programa_atual, proximo_programa, detetar_pais,
                       GENERO_OUTROS, IDIOMAS_CONHECIDOS, POSICOES_FILE)

VLC_PATH = r"C:\Program Files\VideoLAN\VLC\vlc.exe"
# Retomar filmes/séries: só guardamos a posição de streams com duração (>= 5 min)
# onde se pode saltar no tempo; ignoramos os primeiros 10 s e o último minuto.
POSICAO_MIN_MS = 10_000
FIM_MARGEM_MS = 60_000
DURACAO_MIN_RETOMAR_MS = 5 * 60_000


def formatar_tempo(ms):
    s = max(0, int(ms // 1000))
    h, resto = divmod(s, 3600)
    m, s = divmod(resto, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class JanelaFullscreen(QWidget):
    """Janela de ecrã inteiro onde o MESMO leitor embutido passa a desenhar o
    vídeo (set_hwnd). Assim o som, a posição e a ligação ao servidor mantêm-se
    -- ao contrário de abrir um segundo VLC. Esc / duplo-clique fecham;
    Espaço = pausa; setas ←/→ = -/+ 10 s."""
    fechada = Signal()

    def __init__(self, ao_alternar_pausa, ao_saltar):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self.setWindowTitle("IPTV Manager -- ecrã inteiro")
        self.setStyleSheet("background-color: black;")
        self.setAttribute(Qt.WA_NativeWindow, True)
        self.setFocusPolicy(Qt.StrongFocus)
        self._ao_alternar_pausa = ao_alternar_pausa
        self._ao_saltar = ao_saltar

    def keyPressEvent(self, event):
        tecla = event.key()
        if tecla in (Qt.Key_Escape, Qt.Key_F, Qt.Key_Return, Qt.Key_Enter):
            self.close()
        elif tecla == Qt.Key_Space:
            self._ao_alternar_pausa()
        elif tecla == Qt.Key_Left:
            self._ao_saltar(-10_000)
        elif tecla == Qt.Key_Right:
            self._ao_saltar(10_000)
        else:
            super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.close()

    def closeEvent(self, event):
        self.fechada.emit()
        super().closeEvent(event)


class SliderSaltar(QSlider):
    """Barra de progresso em que um clique salta logo para esse ponto
    (o QSlider normal só avança aos "saltos de página")."""
    saltou = Signal(int)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.maximum() > 0:
            valor = QStyle.sliderValueFromPosition(
                self.minimum(), self.maximum(), int(event.position().x()), max(1, self.width()))
            self.setValue(valor)
            self.saltou.emit(valor)
        super().mousePressEvent(event)
LOG_FICHEIRO = "log_app.txt"
CANAIS_BONS_FICHEIRO = "canais_bons.json"
SERVIDOR_BASE = "http://127.0.0.1:9999"
FAVORITOS_TAB = "! Favoritos"
VIDEO_EMBUTIDO_LARGURA = 540
VIDEO_EMBUTIDO_ALTURA = 304

# ==========================
# PALETA DE CORES -- ponto único de verdade (igual em espírito à versão
# Tkinter, ajustada para o visual mais "chip/badge" do mockup aprovado).
# ==========================
COR_FUNDO = "#1b1b1f"
COR_FUNDO_SIDEBAR = "#141417"
COR_FUNDO_CARD = "#23232a"
COR_FUNDO_CAMPO = "#101013"
COR_LINHA_ALT = "#202028"
COR_BORDA = "#2e2e36"
COR_PRETO = "#000000"

COR_TEXTO = "#f2f2f5"
COR_TEXTO_SECUNDARIO = "#b6b6c0"
COR_TEXTO_FRACO = "#82828d"

COR_ACCENT = "#3aa0ff"
COR_ACCENT_BG = "#1c3a52"
COR_SUCESSO = "#36c97a"
COR_SUCESSO_BG = "#173b2b"
COR_ERRO = "#ff6868"
COR_ERRO_BG = "#3b1818"
COR_AVISO = "#ffb648"
COR_AVISO_SUAVE = "#cccc88"
COR_FAVORITO = "#ffcc66"
COR_LOG_TEXTO = "#00ff00"   # verde "terminal" para o log da página de Testes


def folha_de_estilo():
    """QSS global da app -- ponto único para mudar o visual."""
    return f"""
    QMainWindow, QWidget {{
        background-color: {COR_FUNDO};
        color: {COR_TEXTO};
        font-family: "Segoe UI";
        font-size: 10pt;
    }}
    QWidget#Sidebar {{
        background-color: {COR_FUNDO_SIDEBAR};
    }}
    QLabel#MarcaApp {{
        font-size: 13pt;
        font-weight: 600;
        padding: 4px 4px 2px 4px;
    }}
    QFrame#SeparadorSidebar {{
        background-color: {COR_BORDA};
        max-height: 1px;
        min-height: 1px;
    }}
    QPushButton#NavButton {{
        text-align: left;
        padding: 10px 12px;
        border: none;
        border-radius: 8px;
        color: {COR_TEXTO_SECUNDARIO};
        background-color: transparent;
        font-size: 10pt;
    }}
    QPushButton#NavButton:hover {{
        background-color: {COR_FUNDO_CARD};
    }}
    QPushButton#NavButton:checked {{
        background-color: {COR_ACCENT_BG};
        color: {COR_ACCENT};
        font-weight: 600;
    }}
    QLabel#TituloPagina {{
        font-size: 18pt;
        font-weight: 600;
    }}
    QFrame#CartaoMetrica {{
        background-color: {COR_FUNDO_CARD};
        border-radius: 10px;
    }}
    QLabel#RotuloMetrica {{
        color: {COR_TEXTO_FRACO};
        font-size: 9pt;
    }}
    QLabel#ValorMetrica {{
        font-size: 17pt;
        font-weight: 600;
    }}
    QLineEdit, QComboBox {{
        background-color: {COR_FUNDO_CAMPO};
        border: 1px solid {COR_BORDA};
        border-radius: 6px;
        padding: 6px 10px;
        color: {COR_TEXTO};
        selection-background-color: {COR_ACCENT_BG};
    }}
    QLineEdit:focus, QComboBox:focus {{
        border: 1px solid {COR_ACCENT};
    }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QPushButton {{
        background-color: {COR_FUNDO_CARD};
        border: 1px solid {COR_BORDA};
        border-radius: 6px;
        padding: 7px 14px;
        color: {COR_TEXTO};
    }}
    QPushButton:hover {{
        background-color: {COR_BORDA};
    }}
    QPushButton:disabled {{
        color: {COR_TEXTO_FRACO};
    }}
    QPushButton#BotaoPerigo {{
        background-color: {COR_ERRO_BG};
        color: {COR_ERRO};
        border: 1px solid {COR_ERRO};
    }}
    QPushButton#BotaoPerigo:hover {{
        background-color: {COR_ERRO};
        color: {COR_FUNDO};
    }}
    QPushButton#BotaoPrimario {{
        background-color: {COR_ACCENT_BG};
        color: {COR_ACCENT};
        border: 1px solid {COR_ACCENT};
    }}
    QPushButton#BotaoPrimario:hover {{
        background-color: {COR_ACCENT};
        color: {COR_FUNDO};
    }}
    QTableView {{
        background-color: {COR_FUNDO_CARD};
        alternate-background-color: {COR_LINHA_ALT};
        gridline-color: transparent;
        border: 1px solid {COR_BORDA};
        border-radius: 8px;
        selection-background-color: {COR_ACCENT_BG};
        selection-color: {COR_TEXTO};
        outline: none;
    }}
    QTableView::item {{
        padding: 2px 6px;
    }}
    QHeaderView::section {{
        background-color: {COR_FUNDO_SIDEBAR};
        color: {COR_TEXTO_SECUNDARIO};
        padding: 7px 6px;
        border: none;
        font-weight: 600;
    }}
    QListWidget {{
        background-color: transparent;
        border: none;
        color: {COR_TEXTO_SECUNDARIO};
        font-size: 9pt;
        outline: none;
    }}
    QListWidget::item {{
        padding: 5px 6px;
        border-radius: 5px;
    }}
    QListWidget::item:hover {{
        background-color: {COR_FUNDO_SIDEBAR};
    }}
    QListWidget::item:selected {{
        background-color: {COR_ACCENT_BG};
        color: {COR_TEXTO};
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 10px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {COR_BORDA};
        border-radius: 5px;
        min-height: 24px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    """


def icone(nome_fa, cor=COR_TEXTO_SECUNDARIO):
    """Devolve um QIcon do qtawesome, ou None se a biblioteca não estiver
    instalada -- quem chama deve ter sempre uma alternativa em texto."""
    if not QTA_DISPONIVEL:
        return None
    try:
        return qta.icon(nome_fa, color=cor)
    except Exception:
        return None


def extrair_nome(extinf):
    if extinf and "," in extinf:
        return extinf.split(",", 1)[1].strip()
    return extinf or "(sem nome)"


def extrair_logo(extinf):
    m = re.search(r'tvg-logo="([^"]*)"', extinf or "")
    return m.group(1) if m and m.group(1) else None


def nome_com_idioma(canal):
    """Nome do canal com o idioma à frente -- "[PT] TVI+" -- só quando o
    idioma é conhecido (não aparece para "Outros", que representa "não
    sabemos"). Pedido explicitamente para facilitar a leitura no TiviMate e
    apps semelhantes, onde só se vê o nome do canal, sem coluna de idioma à
    parte. Não altera a lógica de deteção/edição de idioma -- é só uma
    forma diferente de MOSTRAR o nome."""
    nome = extrair_nome(canal.get("extinf", ""))
    idioma = canal.get("_idioma_display") or idioma_efetivo(canal)
    if idioma and idioma != "Outros":
        return f"[{idioma}] {nome}"
    return nome


def tvg_id_de(extinf):
    m = re.search(r'tvg-id="([^"]*)"', extinf or "")
    return m.group(1) if m else ""


# ==========================
# MODELO DE DADOS DA TABELA DE CANAIS
# ==========================

COLUNAS = ["Canal", "", "", "", "Qualidade", "Género", "Idioma", "País",
           "Lista", "Latência", "A dar agora", "A seguir"]
COL_NOME, COL_ATIVO, COL_PREVIEW, COL_FAVORITO = 0, 1, 2, 3
COL_QUALIDADE, COL_GENERO, COL_IDIOMA, COL_PAIS = 4, 5, 6, 7
COL_LISTA, COL_LATENCIA, COL_AGORA, COL_SEGUIR = 8, 9, 10, 11

COLUNAS_BADGE = (COL_QUALIDADE, COL_IDIOMA)
COLUNAS_ICONE = (COL_ATIVO, COL_PREVIEW, COL_FAVORITO)
COLUNAS_ORDENAVEIS = (COL_NOME, COL_QUALIDADE, COL_GENERO, COL_IDIOMA, COL_LATENCIA)


class ModeloCanais(QAbstractTableModel):
    """Liga a lista de canais (lista de dicts, igual à do iptv_core) à
    QTableView. Ao contrário da versão Tkinter, NÃO precisa de paginação
    manual -- o Qt só chama data() para as linhas mesmo visíveis no ecrã,
    mesmo com milhares de canais (paginação "<< Anterior / Seguinte >>"
    deixou de fazer sentido, o scroll normal já é eficiente)."""

    def __init__(self, canais, nomes_listas, epg_index, logo_cache=None, parent=None):
        super().__init__(parent)
        self._canais = canais
        self._nomes_listas = nomes_listas
        self._epg_index = epg_index
        # dict url_logo -> QPixmap, dono é a página (PaginaPorGenero) -- aqui
        # guardamos só a REFERÊNCIA (nunca reatribuída, só mutada), por isso
        # sobrevive a substituir_canais() sem precisar de a passar de novo
        self._logo_cache = logo_cache if logo_cache is not None else {}

    def rowCount(self, parent=QModelIndex()):
        return len(self._canais)

    def columnCount(self, parent=QModelIndex()):
        return len(COLUNAS)

    def headerData(self, secao, orientacao, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientacao == Qt.Horizontal:
            return COLUNAS[secao]
        return None

    def canal_na_linha(self, linha):
        if 0 <= linha < len(self._canais):
            return self._canais[linha]
        return None

    def substituir_canais(self, canais, epg_index=None, nomes_listas=None):
        self.beginResetModel()
        self._canais = canais
        if epg_index is not None:
            self._epg_index = epg_index
        if nomes_listas is not None:
            self._nomes_listas = nomes_listas
        self.endResetModel()

    def atualizar_linha(self, linha):
        self.dataChanged.emit(self.index(linha, 0), self.index(linha, self.columnCount() - 1))

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        canal = self._canais[index.row()]
        col = index.column()
        extinf = canal.get("extinf", "") or ""

        if role == Qt.UserRole:
            return canal

        if role == Qt.DecorationRole and col == COL_NOME:
            url_logo = extrair_logo(extinf)
            if url_logo and url_logo in self._logo_cache:
                return self._logo_cache[url_logo]
            return None

        if role == Qt.TextAlignmentRole:
            if col == COL_LATENCIA:
                return Qt.AlignRight | Qt.AlignVCenter
            if col in COLUNAS_ICONE or col in COLUNAS_BADGE:
                return Qt.AlignCenter
            return Qt.AlignLeft | Qt.AlignVCenter

        if role == Qt.DisplayRole:
            if col == COL_NOME:
                return nome_com_idioma(canal)
            if col == COL_QUALIDADE:
                return detetar_qualidade(extinf).upper()
            if col == COL_GENERO:
                return canal.get("_genero_display") or (detetar_genero(extinf) or GENERO_OUTROS)
            if col == COL_IDIOMA:
                return canal.get("_idioma_display") or idioma_efetivo(canal)
            if col == COL_PAIS:
                return detetar_pais(extinf) or "—"
            if col == COL_LISTA:
                return self._nomes_listas.get(canal.get("lista_origem"), "—")
            if col == COL_LATENCIA:
                lat = canal.get("latencia")
                return f"{lat} ms" if isinstance(lat, (int, float)) else "—"
            if col == COL_AGORA:
                return programa_atual(self._epg_index, tvg_id_de(extinf)) or "—"
            if col == COL_SEGUIR:
                return proximo_programa(self._epg_index, tvg_id_de(extinf)) or "—"
            return None
        return None


# ==========================
# DELEGADO -- desenha ✓ / ▶ / ★ / badges; o resto fica com o desenho normal
# ==========================

class DelegadoCanal(QStyledItemDelegate):
    def paint(self, painter, option, index):
        col = index.column()
        if col not in COLUNAS_ICONE and col not in COLUNAS_BADGE:
            super().paint(painter, option, index)
            return

        super().paint(painter, option, index)  # fundo/seleção/zebra primeiro
        canal = index.data(Qt.UserRole) or {}
        painter.save()
        rect = option.rect

        if col == COL_ATIVO:
            ativo = canal.get("ativo", True)
            self._desenhar_icone(painter, rect, "fa5s.check" if ativo else "fa5s.square",
                                 COR_SUCESSO if ativo else COR_TEXTO_FRACO,
                                 "✓" if ativo else "—")
        elif col == COL_PREVIEW:
            self._desenhar_icone(painter, rect, "fa5s.play", COR_ACCENT, "▶")
        elif col == COL_FAVORITO:
            favorito = canal.get("favorito", False)
            self._desenhar_icone(painter, rect, "fa5s.star" if favorito else "fa5.star",
                                 COR_FAVORITO if favorito else COR_TEXTO_FRACO,
                                 "★" if favorito else "☆")
        elif col in COLUNAS_BADGE:
            texto = index.data(Qt.DisplayRole) or ""
            self._desenhar_badge(painter, rect, texto)

        painter.restore()

    def _desenhar_icone(self, painter, rect, nome_fa, cor, texto_alt):
        ic = icone(nome_fa, cor)
        if ic:
            pix = ic.pixmap(15, 15)
            x = rect.center().x() - pix.width() // 2
            y = rect.center().y() - pix.height() // 2
            painter.drawPixmap(x, y, pix)
        else:
            painter.setPen(QColor(cor))
            painter.drawText(rect, Qt.AlignCenter, texto_alt)

    def _desenhar_badge(self, painter, rect, texto):
        if not texto:
            return
        fonte = QFont(painter.font())
        fonte.setPointSize(8)
        fonte.setBold(True)
        painter.setFont(fonte)
        largura_texto = painter.fontMetrics().horizontalAdvance(texto) + 16
        badge_rect = QRect(0, 0, largura_texto, 19)
        badge_rect.moveCenter(rect.center())
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(COR_ACCENT_BG))
        painter.drawRoundedRect(badge_rect, 9, 9)
        painter.setPen(QColor(COR_ACCENT))
        painter.drawText(badge_rect, Qt.AlignCenter, texto)


# ==========================
# TABELA -- trata os cliques nas colunas de ação (✓ / ▶ / ★)
# ==========================

class TabelaCanais(QTableView):
    acaoAtivo = Signal(int)     # linha
    acaoFavorito = Signal(int)  # linha
    pedidoTocar = Signal(int)   # linha

    def __init__(self, modelo, parent=None):
        super().__init__(parent)
        self.setModel(modelo)
        self.setItemDelegate(DelegadoCanal(self))
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setMouseTracking(True)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(32)

        cabecalho = self.horizontalHeader()
        cabecalho.setSectionResizeMode(COL_NOME, QHeaderView.Stretch)
        for col in range(1, len(COLUNAS)):
            cabecalho.setSectionResizeMode(col, QHeaderView.Fixed)
        larguras = {COL_ATIVO: 30, COL_PREVIEW: 30, COL_FAVORITO: 30, COL_QUALIDADE: 90,
                   COL_GENERO: 110, COL_IDIOMA: 60, COL_PAIS: 115, COL_LISTA: 130,
                   COL_LATENCIA: 75, COL_AGORA: 150, COL_SEGUIR: 150}
        for col, largura in larguras.items():
            self.setColumnWidth(col, largura)
        cabecalho.setSectionsClickable(True)

    def mousePressEvent(self, event):
        indice = self.indexAt(event.position().toPoint())
        if indice.isValid() and event.button() == Qt.LeftButton:
            col = indice.column()
            if col == COL_ATIVO:
                self.acaoAtivo.emit(indice.row())
                return
            if col == COL_FAVORITO:
                self.acaoFavorito.emit(indice.row())
                return
            if col == COL_PREVIEW:
                self.pedidoTocar.emit(indice.row())
                return
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            linhas = self.selectionModel().selectedRows()
            if linhas:
                self.pedidoTocar.emit(linhas[0].row())
                return
        super().keyPressEvent(event)


CHAVES_ORDENACAO = {
    COL_NOME: lambda c: extrair_nome(c.get("extinf", "")).lower(),
    COL_QUALIDADE: lambda c: detetar_qualidade(c.get("extinf", "")),
    COL_GENERO: lambda c: (c.get("_genero_display") or detetar_genero(c.get("extinf", "")) or "").lower(),
    COL_IDIOMA: lambda c: c.get("_idioma_display") or idioma_efetivo(c),
    COL_LATENCIA: lambda c: c.get("latencia") if isinstance(c.get("latencia"), (int, float)) else 999999,
}


# ==========================
# CARREGAMENTO EM SEGUNDO PLANO (canais + EPG)
# ==========================

class _LogoBridge(QObject):
    """Ponte de sinal para os downloads de logos -- cada logo é descarregado
    numa thread solta (threading.Thread, como no Tkinter), e esta ponte
    entrega o resultado de volta à thread principal em segurança (só aí é
    que se pode mexer em QPixmap/widgets)."""
    pronto = Signal(str, bytes)  # url do logo, conteúdo (bytes) da imagem


class CarregamentoCanaisWorker(QThread):
    """Lê canais_bons.json, listas.json e (opcionalmente) o EPG, fora da
    thread principal -- é a parte pesada do arranque (e de qualquer
    "Atualizar"), em particular o parsing do XML do EPG, que pode ter
    centenas de milhares de entradas. Sem isto, a janela congela enquanto
    lê."""
    pronto = Signal(object, object, object, object)  # canais, nomes_listas, epg_index (ou None), ultima_atualizacao

    def __init__(self, core, refresh_epg, parent=None):
        super().__init__(parent)
        self.core = core
        self.refresh_epg = refresh_epg

    def run(self):
        resumo = self.core.resumo_canais()
        listas = self.core.ver_listas()
        nomes_listas = {i: (l.get("nome") or f"Lista {i}") for i, l in enumerate(listas, start=1)}
        epg_index = carregar_epg_index() if self.refresh_epg else None
        self.pronto.emit(resumo["canais_bons"], nomes_listas, epg_index, resumo["ultima_atualizacao"])


# ==========================
# PÁGINA "POR GÉNERO"
# ==========================

class PaginaPorGenero(QWidget):
    # ativos, favoritos, texto da última atualização -> sidebar
    metricas_mudaram = Signal(int, int, int, str)

    def __init__(self, core, parent=None):
        super().__init__(parent)
        self.core = core
        self._coluna_ordenacao = None
        self._ordem_desc = False
        self._canais_completos = []
        self._nomes_listas = {}
        self._epg_index = {}
        self._listas_sessao = None  # None = todas; ou set de índices escolhidos no arranque
        self._epg_carregado = False  # só fazemos parsing do EPG na 1ª vez (é o mais pesado)
        self._worker_carregamento = None
        self._genero_preferido_pendente = None
        self._ultima_atualizacao = None
        self._ja_carregou = False

        # ---- Logos dos canais (carregamento preguiçoso) ----
        # Igual em espírito ao que tínhamos no Tkinter: só pedimos o logo das
        # linhas que estão mesmo visíveis no ecrã (não os milhares todos de
        # uma vez), e cada logo só é pedido uma única vez (mesmo se falhar).
        self._logo_cache = {}       # url do logo -> QPixmap já redimensionada
        self._logos_pedidos = set()  # urls já pedidos (sucesso ou falha -- não repete)
        self._logo_bridge = _LogoBridge()
        self._logo_bridge.pronto.connect(self._quando_logo_pronto)
        self._timer_logos = QTimer(self)
        self._timer_logos.timeout.connect(self._verificar_logos_visiveis)
        self._timer_logos.start(500)

        self._vlc_instance = None
        self._vlc_player = None
        self._timer_playback = None
        self._url_atual_embutido = None
        self._nome_atual_embutido = ""
        self._posicoes = self._carregar_posicoes()   # url -> {"pos", "dur", "nome", "t"}
        self._janela_fs = None            # JanelaFullscreen, quando aberta
        self._audio_pendente = None       # {"vol", "ciclos"}: reaplicar som depois de trocar de janela
        self._pos_retomar = None          # ms a saltar quando o stream arrancar
        self._slider_a_arrastar = False
        self._ciclos_progresso = 0
        if PYTHON_VLC_DISPONIVEL:
            self._vlc_instance = vlc.Instance("--quiet")
            self._vlc_player = self._vlc_instance.media_player_new()

        self._construir_layout()
        self._timer_progresso = QTimer(self)
        self._timer_progresso.timeout.connect(self._atualizar_progresso)
        self._timer_progresso.start(500)
        # NÃO carregamos os canais aqui de propósito: o carregamento (pesado)
        # só acontece depois do diálogo de arranque dizer QUE listas queremos
        # -- ver definir_filtro_sessao(), chamado pela JanelaPrincipal.

    # ---------- construção ----------

    def _construir_layout(self):
        layout_principal = QVBoxLayout(self)
        layout_principal.setContentsMargins(20, 20, 20, 20)
        layout_principal.setSpacing(14)

        linha_topo = QHBoxLayout()
        bloco_titulo = QVBoxLayout()
        titulo = QLabel("Por género")
        titulo.setObjectName("TituloPagina")
        bloco_titulo.addWidget(titulo)
        self.label_status_preview = QLabel("")
        self.label_status_preview.setStyleSheet(f"color: {COR_SUCESSO}; font-size: 9pt;")
        bloco_titulo.addWidget(self.label_status_preview)
        linha_topo.addLayout(bloco_titulo)
        linha_topo.addStretch()
        linha_topo.addWidget(self._construir_painel_video())
        layout_principal.addLayout(linha_topo)

        linha_filtros = QHBoxLayout()
        self.campo_busca = QLineEdit()
        self.campo_busca.setPlaceholderText("Procurar canal...")
        self.campo_busca.textChanged.connect(self._aplicar_filtro_atual)
        self.combo_genero = QComboBox()
        self.combo_genero.setMinimumWidth(200)
        self.combo_genero.currentIndexChanged.connect(self._ao_mudar_genero)
        self.botao_renomear_genero = QPushButton("Renomear género")
        ic_editar = icone("fa5s.edit", COR_TEXTO_SECUNDARIO)
        if ic_editar:
            self.botao_renomear_genero.setIcon(ic_editar)
        self.botao_renomear_genero.clicked.connect(self._renomear_genero_atual)
        self.botao_excluir_genero = QPushButton("Excluir género inteiro")
        self.botao_excluir_genero.setObjectName("BotaoPerigo")
        ic_excluir_genero = icone("fa5s.trash-alt", COR_ERRO)
        if ic_excluir_genero:
            self.botao_excluir_genero.setIcon(ic_excluir_genero)
        self.botao_excluir_genero.clicked.connect(self._excluir_genero_atual)
        self.botao_atualizar = QPushButton("Atualizar")
        ic_refresh = icone("fa5s.sync-alt", COR_TEXTO_SECUNDARIO)
        if ic_refresh:
            self.botao_atualizar.setIcon(ic_refresh)
        self.botao_atualizar.clicked.connect(lambda: self.recarregar_dados(refresh_epg=True))
        linha_filtros.addWidget(self.campo_busca, stretch=1)
        linha_filtros.addWidget(self.combo_genero)
        linha_filtros.addWidget(self.botao_renomear_genero)
        linha_filtros.addWidget(self.botao_excluir_genero)
        linha_filtros.addWidget(self.botao_atualizar)
        layout_principal.addLayout(linha_filtros)

        # Linha com a URL do género atualmente selecionado (para colar no
        # VLC/TiviMate). Escondida em Favoritos e durante uma pesquisa, onde
        # não há um "género" único a que corresponda uma URL.
        self.linha_url_genero = QHBoxLayout()
        self.label_url_genero_rotulo = QLabel("URL desta lista (VLC/TiviMate):")
        self.label_url_genero_rotulo.setStyleSheet(f"color: {COR_TEXTO_FRACO}; font-size: 9pt;")
        self.campo_url_genero = QLineEdit()
        self.campo_url_genero.setReadOnly(True)
        self.botao_copiar_url_genero = QPushButton("Copiar")
        self.botao_copiar_url_genero.clicked.connect(
            lambda: QApplication.clipboard().setText(self.campo_url_genero.text()))
        self.linha_url_genero.addWidget(self.label_url_genero_rotulo)
        self.linha_url_genero.addWidget(self.campo_url_genero, stretch=1)
        self.linha_url_genero.addWidget(self.botao_copiar_url_genero)
        layout_principal.addLayout(self.linha_url_genero)

        self.label_contagem = QLabel("Canais (0)")
        self.label_contagem.setStyleSheet(f"color: {COR_TEXTO_FRACO}; font-size: 9pt;")
        layout_principal.addWidget(self.label_contagem)

        self.modelo = ModeloCanais([], {}, {}, self._logo_cache)
        self.tabela = TabelaCanais(self.modelo)
        self.tabela.horizontalHeader().sectionClicked.connect(self._ao_clicar_cabecalho)
        self.tabela.doubleClicked.connect(self._ao_duplo_clique)
        self.tabela.acaoAtivo.connect(self._alternar_ativo)
        self.tabela.acaoFavorito.connect(self._alternar_favorito)
        self.tabela.pedidoTocar.connect(self._tocar_preview_linha)
        layout_principal.addWidget(self.tabela, stretch=1)
        self.tabela.selectionModel().selectionChanged.connect(self._ao_mudar_selecao)

        linha_inferior = QHBoxLayout()
        linha_inferior.addWidget(QLabel("URL do canal selecionado:"))
        self.campo_url_selecionado = QLineEdit()
        self.campo_url_selecionado.setReadOnly(True)
        linha_inferior.addWidget(self.campo_url_selecionado, stretch=1)
        botao_copiar = QPushButton("Copiar")
        botao_copiar.clicked.connect(self._copiar_url_selecionado)
        linha_inferior.addWidget(botao_copiar)
        botao_apagar = QPushButton("Apagar selecionados")
        botao_apagar.setObjectName("BotaoPerigo")
        ic_trash = icone("fa5s.trash-alt", COR_ERRO)
        if ic_trash:
            botao_apagar.setIcon(ic_trash)
        botao_apagar.clicked.connect(self._apagar_selecionados)
        linha_inferior.addWidget(botao_apagar)
        layout_principal.addLayout(linha_inferior)

        self._construir_overlay_carregamento()

    def _construir_overlay_carregamento(self):
        """Painel escuro semi-transparente que cobre a página inteira
        durante o carregamento -- impossível de não notar, ao contrário do
        antigo texto pequeno no canto. Widget solto (não está no layout),
        posicionado manualmente sobre tudo o resto (ver resizeEvent)."""
        self._overlay_carregamento = QWidget(self)
        self._overlay_carregamento.setAttribute(Qt.WA_StyledBackground, True)
        self._overlay_carregamento.setStyleSheet("background-color: rgba(10, 10, 12, 200);")

        layout_overlay = QVBoxLayout(self._overlay_carregamento)
        layout_overlay.setAlignment(Qt.AlignCenter)

        cartao = QFrame()
        cartao.setStyleSheet(
            f"background-color: {COR_FUNDO_CARD}; border-radius: 12px; padding: 28px;")
        cartao.setFixedWidth(340)
        layout_cartao = QVBoxLayout(cartao)
        layout_cartao.setSpacing(14)

        self._label_overlay = QLabel("A carregar listas e canais...")
        self._label_overlay.setAlignment(Qt.AlignCenter)
        self._label_overlay.setWordWrap(True)
        self._label_overlay.setStyleSheet(f"color: {COR_TEXTO}; font-size: 12pt; font-weight: 600;")
        layout_cartao.addWidget(self._label_overlay)

        barra_overlay = QProgressBar()
        barra_overlay.setRange(0, 0)  # indeterminada -- estilo "a trabalhar nisto"
        barra_overlay.setTextVisible(False)
        layout_cartao.addWidget(barra_overlay)

        legenda_overlay = QLabel("Pode demorar mais se tiveres muitas listas escolhidas.")
        legenda_overlay.setAlignment(Qt.AlignCenter)
        legenda_overlay.setWordWrap(True)
        legenda_overlay.setStyleSheet(f"color: {COR_TEXTO_FRACO}; font-size: 9pt;")
        layout_cartao.addWidget(legenda_overlay)

        layout_overlay.addWidget(cartao)
        self._overlay_carregamento.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_overlay_carregamento"):
            self._overlay_carregamento.setGeometry(self.rect())

    def _mostrar_overlay_carregamento(self, texto="A carregar listas e canais..."):
        self._label_overlay.setText(texto)
        self._overlay_carregamento.setGeometry(self.rect())
        self._overlay_carregamento.show()
        self._overlay_carregamento.raise_()

    def _esconder_overlay_carregamento(self):
        self._overlay_carregamento.hide()

    # ---------- logos dos canais (carregamento preguiçoso) ----------

    def _verificar_logos_visiveis(self):
        """Corre a cada 500ms (ver __init__): vê que linhas da tabela estão
        mesmo visíveis no ecrã agora e só pede o logo dessas -- evita pedir
        os logos de milhares de canais de uma vez só. Não faz nada se a
        página não estiver visível (QStackedWidget esconde-a quando estás
        noutra página) -- poupa trabalho à toa."""
        if not self.isVisible() or self.modelo.rowCount() == 0:
            return
        viewport = self.tabela.viewport()
        indice_topo = self.tabela.indexAt(QPoint(1, 1))
        indice_fundo = self.tabela.indexAt(QPoint(1, viewport.height() - 1))
        if not indice_topo.isValid():
            return
        linha_inicio = indice_topo.row()
        linha_fim = indice_fundo.row() if indice_fundo.isValid() else self.modelo.rowCount() - 1

        for linha in range(linha_inicio, linha_fim + 1):
            canal = self.modelo.canal_na_linha(linha)
            if not canal:
                continue
            url_logo = extrair_logo(canal.get("extinf", ""))
            if not url_logo or url_logo in self._logo_cache or url_logo in self._logos_pedidos:
                continue
            self._logos_pedidos.add(url_logo)
            threading.Thread(target=self._baixar_logo, args=(url_logo,), daemon=True).start()

    def _baixar_logo(self, url_logo):
        """Corre numa thread solta -- nunca tocar em widgets Qt aqui dentro,
        só rede. O resultado volta à thread principal via _logo_bridge."""
        try:
            resposta = requests.get(url_logo, timeout=6)
            if resposta.status_code == 200 and resposta.content:
                self._logo_bridge.pronto.emit(url_logo, resposta.content)
        except Exception:
            pass  # falha silenciosa -- já está em _logos_pedidos, não tenta outra vez

    def _quando_logo_pronto(self, url_logo, dados):
        """Corre na thread principal (sinal Qt) -- aqui já é seguro criar o
        QPixmap e repintar a tabela."""
        pixmap = QPixmap()
        if not pixmap.loadFromData(dados):
            return
        escalado = pixmap.scaled(26, 26, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self._logo_cache[url_logo] = escalado
        if self.modelo.rowCount() > 0:
            topo = self.modelo.index(0, COL_NOME)
            fundo = self.modelo.index(self.modelo.rowCount() - 1, COL_NOME)
            self.modelo.dataChanged.emit(topo, fundo, [Qt.DecorationRole])

    def _construir_painel_video(self):
        painel = QFrame()
        layout = QVBoxLayout(painel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.frame_video = QFrame()
        self.frame_video.setFixedSize(VIDEO_EMBUTIDO_LARGURA, VIDEO_EMBUTIDO_ALTURA)
        self.frame_video.setStyleSheet(f"background-color: {COR_PRETO}; border-radius: 8px;")
        if not PYTHON_VLC_DISPONIVEL:
            aviso = QLabel("python-vlc não está instalado\n(pip install python-vlc)")
            aviso.setAlignment(Qt.AlignCenter)
            aviso.setStyleSheet(f"color: {COR_TEXTO_FRACO};")
            layout_aviso = QVBoxLayout(self.frame_video)
            layout_aviso.addWidget(aviso)
        layout.addWidget(self.frame_video)

        linha_titulo = QHBoxLayout()
        self.label_video_titulo = QLabel("")
        self.label_video_titulo.setStyleSheet(f"color: {COR_TEXTO_SECUNDARIO}; font-size: 9pt;")
        linha_titulo.addWidget(self.label_video_titulo, stretch=1)
        botao_parar = QPushButton("Parar")
        botao_parar.clicked.connect(self.parar_preview_embutido)
        botao_fullscreen = QPushButton("Fullscreen")
        botao_fullscreen.clicked.connect(self._fullscreen_preview)
        linha_titulo.addWidget(botao_parar)
        linha_titulo.addWidget(botao_fullscreen)
        layout.addLayout(linha_titulo)

        # Pausa/Play + barra de progresso (a barra só aparece em filmes/séries,
        # isto é, streams com duração onde se pode saltar no tempo)
        linha_controlos = QHBoxLayout()
        self.botao_pausa = QPushButton("⏸ Pausa")
        self.botao_pausa.setFixedWidth(90)
        self.botao_pausa.clicked.connect(self._alternar_pausa)
        self.botao_pausa.hide()
        self.slider_progresso = SliderSaltar(Qt.Horizontal)
        self.slider_progresso.setRange(0, 0)
        self.slider_progresso.sliderPressed.connect(lambda: setattr(self, "_slider_a_arrastar", True))
        self.slider_progresso.sliderMoved.connect(self._ao_mover_slider)
        self.slider_progresso.sliderReleased.connect(self._ao_largar_slider)
        self.slider_progresso.saltou.connect(self._saltar_para)
        self.slider_progresso.hide()
        self.label_tempo = QLabel("")
        self.label_tempo.setStyleSheet(f"color: {COR_TEXTO_SECUNDARIO}; font-size: 9pt;")
        self.label_tempo.hide()
        linha_controlos.addWidget(self.botao_pausa)
        linha_controlos.addWidget(self.slider_progresso, stretch=1)
        linha_controlos.addWidget(self.label_tempo)
        layout.addLayout(linha_controlos)

        return painel

    # ---------- dados ----------

    def ao_abrir(self):
        """Ao voltar a esta página, relê o disco se o canais_bons.json mudou
        desde o último carregamento (ex: testes, apagar tudo, listas removidas)."""
        if not self._ja_carregou:
            return
        if self._worker_carregamento and self._worker_carregamento.isRunning():
            return
        try:
            atual = os.path.getmtime(CANAIS_BONS_FICHEIRO)
        except OSError:
            atual = None
        if atual != self._ultima_atualizacao:
            self.recarregar_dados()

    def definir_filtro_sessao(self, listas_sessao):
        """Define quais listas mostrar nesta sessão (None = todas). Chamado
        depois do diálogo de arranque -- é aqui que o primeiro carregamento
        pesado (canais + EPG) acontece, já em segundo plano."""
        self._listas_sessao = listas_sessao
        self.recarregar_dados(refresh_epg=True)

    def recarregar_dados(self, genero_preferido=None, refresh_epg=None):
        """Relê o estado atual do disco (canais + listas, e o EPG se pedido)
        SEM bloquear a janela -- a leitura corre numa thread (ver
        CarregamentoCanaisWorker); aqui só disparamos o pedido e mostramos
        um estado de "a carregar". `genero_preferido` força a abrir nesse
        género quando os dados chegarem (usado depois de renomear um
        género). `refresh_epg`: por defeito só repete o parsing do XML do
        EPG na primeira vez (é a parte mais pesada); passa True para forçar
        (ex: botão "Atualizar", ou depois de atualizar o EPG no Servidor)."""
        if self._worker_carregamento and self._worker_carregamento.isRunning():
            return  # já há um carregamento em curso -- não acumula pedidos
        if refresh_epg is None:
            refresh_epg = not self._epg_carregado

        self._genero_preferido_pendente = genero_preferido
        self.label_contagem.setText("A carregar canais...")
        self.modelo.substituir_canais([], self._epg_index, self._nomes_listas)
        self.combo_genero.setEnabled(False)
        self.campo_busca.setEnabled(False)
        self.botao_atualizar.setEnabled(False)
        self.botao_renomear_genero.setEnabled(False)
        self.botao_excluir_genero.setEnabled(False)
        self._mostrar_overlay_carregamento()

        self._worker_carregamento = CarregamentoCanaisWorker(self.core, refresh_epg, self)
        self._worker_carregamento.pronto.connect(self._quando_dados_prontos)
        self._worker_carregamento.start()

    def _quando_dados_prontos(self, todos, nomes_listas, epg_index, ultima_atualizacao):
        """Corre na thread principal (sinal Qt) quando o worker termina --
        aqui é seguro tocar nos widgets. A partir daqui é trabalho leve
        (já só em memória), por isso continua síncrono."""
        # filtro de sessão: se escolheste só algumas listas no arranque, só
        # mostramos canais dessas listas (o resto continua no disco, intacto)
        if self._listas_sessao:
            self._canais_completos = [c for c in todos
                                      if c.get("lista_origem") in self._listas_sessao]
        else:
            self._canais_completos = todos
        self._nomes_listas = nomes_listas
        if epg_index is not None:
            self._epg_index = epg_index
            self._epg_carregado = True
        self._ultima_atualizacao = ultima_atualizacao
        self._ja_carregou = True

        self.combo_genero.setEnabled(True)
        self.campo_busca.setEnabled(True)
        self.botao_atualizar.setEnabled(True)
        self.botao_renomear_genero.setEnabled(True)
        self.botao_excluir_genero.setEnabled(True)

        genero_preferido = self._genero_preferido_pendente
        etiqueta_atual = self.combo_genero.currentText()
        opcoes, generos = self._opcoes_genero()
        self.combo_genero.blockSignals(True)
        self.combo_genero.clear()
        self.combo_genero.addItems(opcoes)
        indice = -1
        if genero_preferido:
            for i, g in enumerate(generos):
                if g == genero_preferido:
                    indice = i + 1  # +1 porque "Favoritos" ocupa o índice 0
                    break
        else:
            indice = self.combo_genero.findText(etiqueta_atual)
        if indice < 0:
            indice = 1 if len(opcoes) > 1 else 0  # por defeito abre num género real, não em Favoritos
        self.combo_genero.setCurrentIndex(indice)
        self.combo_genero.blockSignals(False)

        self._aplicar_filtro_atual()  # repõe botao_renomear/excluir_genero conforme o género
        self._atualizar_cartoes_metricas()
        self._esconder_overlay_carregamento()

    def _opcoes_genero(self):
        contagens = {}
        total_favoritos = 0
        for c in self._canais_completos:
            g = detetar_genero(c.get("extinf", "")) or GENERO_OUTROS
            contagens[g] = contagens.get(g, 0) + 1
            if c.get("favorito"):
                total_favoritos += 1
        generos = sorted(contagens.keys())
        if GENERO_OUTROS in generos:
            generos.remove(GENERO_OUTROS)
            generos.append(GENERO_OUTROS)
        opcoes = [f"{FAVORITOS_TAB} ({total_favoritos})"] + [f"{g} ({contagens[g]})" for g in generos]
        return opcoes, generos

    def _atualizar_cartoes_metricas(self):
        ativos = sum(1 for c in self._canais_completos if c.get("ativo", True))
        favoritos = sum(1 for c in self._canais_completos if c.get("favorito"))
        total = len(self._canais_completos)
        if self._ultima_atualizacao:
            texto = time.strftime("%Y-%m-%d %H:%M", time.localtime(self._ultima_atualizacao))
        else:
            texto = "nunca"
        self.metricas_mudaram.emit(ativos, favoritos, total, texto)

    def _ao_mudar_genero(self, _indice):
        self.campo_busca.blockSignals(True)
        self.campo_busca.clear()
        self.campo_busca.blockSignals(False)
        self._aplicar_filtro_atual()

    def _atualizar_visibilidade_botoes_genero(self):
        """"Favoritos" não é um género de verdade, e durante uma pesquisa
        não há "género atual" -- nesses casos os botões Renomear/Excluir
        não fazem sentido e ficam escondidos. A linha de URL continua sempre
        visível: em géneros normais mostra /m3u/genero/..., em Favoritos
        mostra /m3u/favoritos."""
        pesquisando = bool(self.campo_busca.text().strip())
        etiqueta = self.combo_genero.currentText()
        eh_favoritos = etiqueta.startswith(FAVORITOS_TAB)
        mostrar_botoes = not pesquisando and not eh_favoritos
        self.botao_renomear_genero.setVisible(mostrar_botoes)
        self.botao_excluir_genero.setVisible(mostrar_botoes)

        # Linha de URL: visível em géneros e em Favoritos; escondida só durante pesquisa
        mostrar_url = not pesquisando
        self.label_url_genero_rotulo.setVisible(mostrar_url)
        self.campo_url_genero.setVisible(mostrar_url)
        self.botao_copiar_url_genero.setVisible(mostrar_url)
        if mostrar_url:
            if eh_favoritos:
                self.campo_url_genero.setText(f"{SERVIDOR_BASE}/m3u/favoritos")
            else:
                genero = etiqueta.rsplit(" (", 1)[0] if " (" in etiqueta else etiqueta
                self.campo_url_genero.setText(
                    f"{SERVIDOR_BASE}/m3u/genero/{urllib.parse.quote(genero)}")

    def _genero_atual_e_urls(self):
        """Devolve (nome_do_genero_atual, urls_dos_canais_desse_genero) com
        base na seleção atual do combo -- ou (None, []) se for Favoritos
        ou se houver uma pesquisa ativa (não há "género atual" nesse caso)."""
        if self.campo_busca.text().strip():
            return None, []
        etiqueta = self.combo_genero.currentText()
        if etiqueta.startswith(FAVORITOS_TAB):
            return None, []
        genero_atual = etiqueta.rsplit(" (", 1)[0] if " (" in etiqueta else etiqueta
        urls = [c["url"] for c in self._canais_completos
               if (detetar_genero(c.get("extinf", "")) or GENERO_OUTROS) == genero_atual]
        return genero_atual, urls

    def _renomear_genero_atual(self):
        genero_atual, urls = self._genero_atual_e_urls()
        if not genero_atual or not urls:
            return
        opcoes = sorted({detetar_genero(c.get("extinf", "")) or GENERO_OUTROS for c in self._canais_completos})
        indice_atual = opcoes.index(genero_atual) if genero_atual in opcoes else 0
        novo, ok = QInputDialog.getItem(
            self, "Renomear género",
            f'Novo nome para os {len(urls)} canal(is) do género "{genero_atual}":\n\n'
            "(Se o novo nome já existir como género, juntam-se a esse -- não cria "
            "um grupo à parte.)",
            opcoes, indice_atual, editable=True)
        if not ok or not novo.strip():
            return
        resultado = self.core.definir_genero_varios_canais(urls, novo.strip())
        if resultado:
            self.recarregar_dados(genero_preferido=resultado)

    def _excluir_genero_atual(self):
        genero_atual, urls = self._genero_atual_e_urls()
        if not genero_atual or not urls:
            return
        resposta = QMessageBox.question(
            self, "Confirmar exclusão do género",
            f'Excluir TODOS os {len(urls)} canal(is) do género "{genero_atual}"?\n\n'
            "Ficam fora de \"Por Género\" e de qualquer reprocessamento até os "
            "restaurares em \"Canais Excluídos\", na barra lateral -- igual ao apagar "
            "individual, só que para o género todo de uma vez.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if resposta != QMessageBox.Yes:
            return
        self.core.apagar_canais_bons(urls)
        self.recarregar_dados()  # o género desapareceu -- volta ao comportamento por defeito

    def _aplicar_filtro_atual(self):
        termo = self.campo_busca.text().strip().lower()
        if termo:
            canais = [c for c in self._canais_completos
                     if termo in extrair_nome(c.get("extinf", "")).lower()]
        else:
            etiqueta = self.combo_genero.currentText()
            if etiqueta.startswith(FAVORITOS_TAB):
                canais = [c for c in self._canais_completos if c.get("favorito")]
            else:
                genero_atual = etiqueta.rsplit(" (", 1)[0] if " (" in etiqueta else etiqueta
                canais = [c for c in self._canais_completos
                         if (detetar_genero(c.get("extinf", "")) or GENERO_OUTROS) == genero_atual]

        if self._coluna_ordenacao in CHAVES_ORDENACAO:
            canais = sorted(canais, key=CHAVES_ORDENACAO[self._coluna_ordenacao],
                            reverse=self._ordem_desc)

        self.modelo.substituir_canais(canais, self._epg_index, self._nomes_listas)
        self.label_contagem.setText(f"Canais ({len(canais)})")
        self._atualizar_visibilidade_botoes_genero()

    # ---------- ordenação ----------

    def _ao_clicar_cabecalho(self, col):
        if col not in COLUNAS_ORDENAVEIS:
            return
        if self._coluna_ordenacao == col:
            self._ordem_desc = not self._ordem_desc
        else:
            self._coluna_ordenacao = col
            self._ordem_desc = False
        self.tabela.horizontalHeader().setSortIndicatorShown(True)
        self.tabela.horizontalHeader().setSortIndicator(
            col, Qt.DescendingOrder if self._ordem_desc else Qt.AscendingOrder)
        self._aplicar_filtro_atual()

    # ---------- ações da tabela ----------

    def _alternar_ativo(self, linha):
        canal = self.modelo.canal_na_linha(linha)
        if not canal:
            return
        novo = not canal.get("ativo", True)
        if self.core.definir_canal_ativo(canal["url"], novo):
            canal["ativo"] = novo
            self.modelo.atualizar_linha(linha)
            self._atualizar_cartoes_metricas()

    def _alternar_favorito(self, linha):
        canal = self.modelo.canal_na_linha(linha)
        if not canal:
            return
        novo = not canal.get("favorito", False)
        if self.core.definir_favorito_canal(canal["url"], novo):
            canal["favorito"] = novo
            self.modelo.atualizar_linha(linha)
            self._atualizar_cartoes_metricas()
            self._atualizar_contagem_favoritos_combo()

    def _atualizar_contagem_favoritos_combo(self):
        """O "! Favoritos (N)" do seletor só era calculado ao carregar os dados,
        por isso ficava desatualizado (ex: "(0)") depois de marcar/desmarcar
        favoritos. Atualiza só o texto desse item, sem mexer na seleção."""
        if self.combo_genero.count() == 0:
            return
        total = sum(1 for c in self._canais_completos if c.get("favorito"))
        self.combo_genero.setItemText(0, f"{FAVORITOS_TAB} ({total})")

    def _ao_duplo_clique(self, indice):
        col = indice.column()
        if col not in (COL_GENERO, COL_IDIOMA):
            return
        canal = self.modelo.canal_na_linha(indice.row())
        if not canal:
            return
        if col == COL_GENERO:
            self._editar_genero(indice.row(), canal)
        else:
            self._editar_idioma(indice.row(), canal)

    def _editar_genero(self, linha, canal):
        opcoes = sorted({detetar_genero(c.get("extinf", "")) or GENERO_OUTROS for c in self._canais_completos})
        atual = canal.get("_genero_display") or detetar_genero(canal.get("extinf", "")) or GENERO_OUTROS
        indice_atual = opcoes.index(atual) if atual in opcoes else 0
        nome_canal = extrair_nome(canal.get("extinf", ""))
        novo, ok = QInputDialog.getItem(
            self, "Editar género", f'Género para "{nome_canal}":', opcoes, indice_atual, editable=True)
        if not ok or not novo.strip():
            return
        resultado = self.core.definir_genero_canal(canal["url"], novo.strip())
        if resultado:
            canal["_genero_display"] = resultado
            self.modelo.atualizar_linha(linha)

    def _opcoes_idioma(self):
        """Todos os idiomas que a app conhece + qualquer idioma manual invulgar
        que já exista nos dados (para não desaparecer da lista se já estiver
        em uso). PT/EN/ES primeiro, depois alfabético, "Outros" sempre por
        último."""
        presentes = {idioma_efetivo(c) for c in self._canais_completos}
        todos = set(IDIOMAS_CONHECIDOS) | {"Outros"} | presentes
        prioridade = {"PT": 0, "EN": 1, "ES": 2}
        return sorted(todos, key=lambda i: (prioridade.get(i, 3 if i != "Outros" else 99), i))

    def _editar_idioma(self, linha, canal):
        opcoes = self._opcoes_idioma()
        atual = canal.get("_idioma_display") or idioma_efetivo(canal)
        indice_atual = opcoes.index(atual) if atual in opcoes else 0
        nome_canal = extrair_nome(canal.get("extinf", ""))
        novo, ok = QInputDialog.getItem(
            self, "Editar idioma", f'Idioma para "{nome_canal}":', opcoes, indice_atual, editable=False)
        if not ok:
            return
        if self.core.definir_idioma_canal(canal["url"], novo):
            canal["_idioma_display"] = novo
            self.modelo.atualizar_linha(linha)

    def _ao_mudar_selecao(self, *_args):
        linhas = self.tabela.selectionModel().selectedRows()
        if linhas:
            canal = self.modelo.canal_na_linha(linhas[0].row())
            self.campo_url_selecionado.setText(canal["url"] if canal else "")
        else:
            self.campo_url_selecionado.setText("")

    def _copiar_url_selecionado(self):
        texto = self.campo_url_selecionado.text()
        if texto:
            QApplication.clipboard().setText(texto)

    def _apagar_selecionados(self):
        linhas = self.tabela.selectionModel().selectedRows()
        if not linhas:
            return
        canais = [self.modelo.canal_na_linha(l.row()) for l in linhas]
        urls = [c["url"] for c in canais if c]
        resposta = QMessageBox.question(
            self, "Confirmar remoção",
            f"Apagar {len(urls)} canal(is) bom(ns)?\n\n"
            "Ficam fora de \"Por Género\" e de qualquer reprocessamento (não voltam "
            "sozinhos, mesmo com \"Reprocessar tudo\") até os restaurares em "
            "\"Canais Excluídos\", na barra lateral.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if resposta != QMessageBox.Yes:
            return
        self.core.apagar_canais_bons(urls)
        self.recarregar_dados()

    # ---------- preview embutido (VLC) ----------

    # -- posições de reprodução (retomar filmes/séries) --

    @staticmethod
    def _carregar_posicoes():
        try:
            with open(POSICOES_FILE, "r", encoding="utf-8") as f:
                dados = json.load(f)
            return dados if isinstance(dados, dict) else {}
        except Exception:
            return {}

    def _gravar_posicoes(self):
        try:
            with open(POSICOES_FILE, "w", encoding="utf-8") as f:
                json.dump(self._posicoes, f, ensure_ascii=False)
        except Exception:
            pass

    def _tempos_player(self):
        """(posição_ms, duração_ms, pode_saltar) do que está a tocar, ou None."""
        if not PYTHON_VLC_DISPONIVEL or not self._vlc_player or not self._url_atual_embutido:
            return None
        try:
            return (self._vlc_player.get_time(), self._vlc_player.get_length(),
                    bool(self._vlc_player.is_seekable()))
        except Exception:
            return None

    def _guardar_posicao(self, gravar=True):
        """Guarda onde estás no filme/série atual (só se tiver duração e
        permitir saltar). Perto do fim apaga -- da próxima vez começa do início."""
        tempos = self._tempos_player()
        if not tempos:
            return
        pos, dur, pode_saltar = tempos
        if not pode_saltar or dur < DURACAO_MIN_RETOMAR_MS or pos < 0:
            return
        url = self._url_atual_embutido
        if dur - pos < FIM_MARGEM_MS:
            self._posicoes.pop(url, None)
        elif pos >= POSICAO_MIN_MS:
            self._posicoes[url] = {"pos": int(pos), "dur": int(dur),
                                   "nome": self._nome_atual_embutido, "t": time.time()}
        else:
            return
        if gravar:
            self._gravar_posicoes()

    def _atualizar_progresso(self):
        """Corre a cada 500 ms: mostra/esconde os controlos, atualiza a barra
        e o tempo, retoma a posição guardada e grava-a de 5 em 5 s."""
        if not PYTHON_VLC_DISPONIVEL or not self._vlc_player or not self._url_atual_embutido:
            return
        try:
            estado = self._vlc_player.get_state()
        except Exception:
            return
        if self._audio_pendente and estado == vlc.State.Playing:
            self._reaplicar_audio()
        ativo = estado in (vlc.State.Playing, vlc.State.Paused)
        self.botao_pausa.setVisible(ativo)
        if estado == vlc.State.Ended:
            self._posicoes.pop(self._url_atual_embutido, None)
            self._gravar_posicoes()
        if not ativo:
            self.slider_progresso.hide()
            self.label_tempo.hide()
            return
        self.botao_pausa.setText("▶ Play" if estado == vlc.State.Paused else "⏸ Pausa")

        tempos = self._tempos_player()
        if not tempos:
            return
        pos, dur, pode_saltar = tempos
        if not pode_saltar or dur <= 0:
            self.slider_progresso.hide()   # canal ao vivo: sem barra
            self.label_tempo.hide()
            return
        if self._pos_retomar is not None and estado == vlc.State.Playing:
            try:
                self._vlc_player.set_time(int(self._pos_retomar))
            except Exception:
                pass
            pos = self._pos_retomar
            self._pos_retomar = None
        self.slider_progresso.show()
        self.label_tempo.show()
        if not self._slider_a_arrastar:
            self.slider_progresso.setRange(0, int(dur))
            self.slider_progresso.setValue(int(max(0, pos)))
            self.label_tempo.setText(f"{formatar_tempo(pos)} / {formatar_tempo(dur)}")
        self._ciclos_progresso += 1
        if self._ciclos_progresso % 10 == 0:   # ~5 s
            self._guardar_posicao()

    def _alternar_pausa(self):
        if not self._vlc_player:
            return
        try:
            em_pausa = self._vlc_player.get_state() == vlc.State.Paused
            self._vlc_player.set_pause(0 if em_pausa else 1)
            self.botao_pausa.setText("⏸ Pausa" if em_pausa else "▶ Play")
        except Exception:
            pass

    def _ao_mover_slider(self, valor):
        self.label_tempo.setText(
            f"{formatar_tempo(valor)} / {formatar_tempo(self.slider_progresso.maximum())}")

    def _ao_largar_slider(self):
        self._slider_a_arrastar = False
        self._saltar_para(self.slider_progresso.value())

    def _saltar_para(self, ms):
        try:
            self._vlc_player.set_time(int(ms))
        except Exception:
            pass

    def _tocar_preview_linha(self, linha):
        canal = self.modelo.canal_na_linha(linha)
        if not canal:
            return
        self.tocar_preview_embutido(canal["url"], extrair_nome(canal.get("extinf", "")))

    def tocar_preview_embutido(self, url, nome=""):
        if not PYTHON_VLC_DISPONIVEL or not self._vlc_player:
            QMessageBox.critical(
                self, "VLC embutido não disponível",
                "Falta instalar a biblioteca:\npip install python-vlc\n\n"
                "(o VLC em si já tens instalado, só falta esta ponte em Python).")
            return
        try:
            if self._url_atual_embutido and self._url_atual_embutido != url:
                self._guardar_posicao()   # guarda onde ficaste no anterior
            self._pos_retomar = None
            guardada = self._posicoes.get(url)
            if guardada and guardada.get("pos", 0) >= POSICAO_MIN_MS:
                resposta = QMessageBox.question(
                    self, "Continuar a ver?",
                    f'"{nome or url}"\n\nContinuar de onde ficaste ({formatar_tempo(guardada["pos"])} '
                    f'de {formatar_tempo(guardada.get("dur", 0))})?\n\n'
                    "Sim = continuar   |   Não = começar do início",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
                if resposta == QMessageBox.Yes:
                    self._pos_retomar = guardada["pos"]
                else:
                    self._posicoes.pop(url, None)
                    self._gravar_posicoes()
            media = self._vlc_instance.media_new(url)
            self._vlc_player.set_media(media)
            self._vlc_player.set_hwnd(int(self.frame_video.winId()))
            self._vlc_player.play()
            self._url_atual_embutido = url
            self._nome_atual_embutido = nome
            self.label_status_preview.setText("")  # limpa o "A abrir... em fullscreen" de um canal anterior
            self.label_video_titulo.setText(f"{nome} -- a ligar...")
            self.label_video_titulo.setStyleSheet(f"color: {COR_AVISO_SUAVE}; font-size: 9pt;")
            self._iniciar_verificacao_playback(url)
        except Exception as e:
            QMessageBox.critical(self, "Erro ao tocar", str(e))

    def _iniciar_verificacao_playback(self, url_pedido):
        if self._timer_playback:
            self._timer_playback.stop()
        self._tentativas_playback = 0
        self._timer_playback = QTimer(self)
        self._timer_playback.timeout.connect(lambda: self._verificar_estado_playback(url_pedido))
        self._timer_playback.start(500)

    def _verificar_estado_playback(self, url_pedido):
        if self._url_atual_embutido != url_pedido or not PYTHON_VLC_DISPONIVEL or not self._vlc_player:
            self._timer_playback.stop()
            return
        nome = self._nome_atual_embutido
        try:
            estado = self._vlc_player.get_state()
        except Exception:
            return

        if estado == vlc.State.Playing:
            self.label_video_titulo.setText(nome)
            self.label_video_titulo.setStyleSheet(f"color: {COR_TEXTO_SECUNDARIO}; font-size: 9pt;")
            self._timer_playback.stop()
            return
        if estado == vlc.State.Error:
            self.label_video_titulo.setText(f"{nome} -- erro: sem resposta do servidor")
            self.label_video_titulo.setStyleSheet(f"color: {COR_ERRO}; font-size: 9pt;")
            self._timer_playback.stop()
            return
        self._tentativas_playback += 1
        if self._tentativas_playback >= 20:  # ~10s de espera (20 x 500ms)
            self.label_video_titulo.setText(f"{nome} -- a demorar muito, pode não estar a responder")
            self.label_video_titulo.setStyleSheet(f"color: {COR_AVISO}; font-size: 9pt;")
            self._timer_playback.stop()
            return
        if estado in (vlc.State.Opening, vlc.State.Buffering):
            self.label_video_titulo.setText(f"{nome} -- a ligar... ({self._tentativas_playback})")
            self.label_video_titulo.setStyleSheet(f"color: {COR_AVISO_SUAVE}; font-size: 9pt;")

    def parar_preview_embutido(self):
        if self._janela_fs is not None:
            self._janela_fs.close()   # devolve o vídeo ao painel antes de parar
        if self._vlc_player:
            try:
                self._guardar_posicao()   # antes do stop, que faz a posição desaparecer
            except Exception:
                pass
            try:
                self._vlc_player.stop()
            except Exception:
                pass
        self._pos_retomar = None
        self.botao_pausa.hide()
        self.slider_progresso.hide()
        self.label_tempo.hide()
        if self._timer_playback:
            self._timer_playback.stop()
        self.label_video_titulo.setText("")
        self.label_status_preview.setText("")

    def _fullscreen_preview(self):
        """Ecrã inteiro com o MESMO leitor embutido: a janela de fullscreen
        passa a ser o sítio onde o vídeo é desenhado. (Antes abríamos um
        segundo VLC, que chegava sem som e disputava a ligação ao servidor.)"""
        if not PYTHON_VLC_DISPONIVEL or not self._vlc_player or not self._url_atual_embutido:
            QMessageBox.information(self, "Nada a tocar", "Escolhe um canal primeiro (▶ ou Enter).")
            return
        if self._janela_fs is not None:
            return
        janela = JanelaFullscreen(self._alternar_pausa, self._saltar_relativo)
        janela.fechada.connect(self._ao_fechar_fullscreen)
        self._janela_fs = janela
        janela.showFullScreen()
        janela.activateWindow()
        janela.setFocus()
        try:
            self._trocar_janela_video(int(janela.winId()))
        except Exception as e:
            janela.close()
            QMessageBox.critical(self, "Erro no ecrã inteiro", str(e))

    def _ao_fechar_fullscreen(self):
        self._janela_fs = None
        try:
            self._trocar_janela_video(int(self.frame_video.winId()))
        except Exception:
            pass

    def _trocar_janela_video(self, hwnd):
        """Muda a janela onde o VLC desenha o vídeo. Chamar só set_hwnd com o
        stream a tocar deixa o ecrã PRETO no Windows (o VLC não recria a saída
        de vídeo), por isso fazemos stop -> set_hwnd -> play e, em filmes e
        séries, voltamos ao ponto onde estávamos. Num canal ao vivo há um
        pequeno corte enquanto volta a ligar."""
        tempos = self._tempos_player()
        retomar = None
        if tempos and tempos[2] and tempos[1] > 0 and tempos[0] > 0:
            retomar = tempos[0]
        try:
            volume = self._vlc_player.audio_get_volume()
        except Exception:
            volume = 100
        if not isinstance(volume, int) or volume <= 0:
            volume = 100
        self._vlc_player.stop()
        self._vlc_player.set_hwnd(hwnd)
        self._pos_retomar = retomar
        self._audio_pendente = None
        # Streams pesados (4K, HD) demoram a largar a ligação e a saída de
        # áudio: voltar a dar play logo a seguir ao stop deixava-os sem som.
        # Esperamos um pouco, e depois reaplicamos volume/mute/faixa durante
        # ~12 s (a saída de áudio também arranca com atraso nestes streams).
        QTimer.singleShot(500, lambda: self._retomar_depois_da_troca(volume))

    def _retomar_depois_da_troca(self, volume):
        if not self._vlc_player or not self._url_atual_embutido:
            return
        try:
            self._vlc_player.play()
        except Exception:
            return
        self._audio_pendente = {"vol": volume, "ciclos": 0}

    def _registar_diagnostico_audio(self, ciclos):
        """Linha em log_app.txt com o estado do áudio -- ajuda a perceber em
        que qualidades/canais o som falha depois de trocar de janela."""
        p = self._vlc_player

        def ler(fn):
            try:
                return fn()
            except Exception:
                return "?"

        try:
            stats_txt = ""
            try:
                stats = vlc.MediaStats()
                p.get_media().get_stats(stats)
                stats_txt = (f" | audio decodificado={stats.decoded_audio} "
                             f"tocado={stats.played_abuffers} perdido={stats.lost_abuffers}")
            except Exception:
                pass
            linha = (f"[{time.strftime('%H:%M:%S')}] audio apos troca (+{ciclos * 0.5:.1f}s): "
                     f"{self._nome_atual_embutido!r} "
                     f"qualidade={ler(lambda: detetar_qualidade(self._nome_atual_embutido))} "
                     f"faixa={ler(lambda: p.audio_get_track())} "
                     f"n_faixas={ler(lambda: len(p.audio_get_track_description() or []))} "
                     f"volume={ler(lambda: p.audio_get_volume())} mudo={ler(lambda: p.audio_get_mute())}{stats_txt}\n")
            with open(LOG_FICHEIRO, "a", encoding="utf-8") as f:
                f.write(linha)
        except Exception:
            pass

    def _reaplicar_audio(self):
        info = self._audio_pendente
        info["ciclos"] += 1
        if info["ciclos"] in (6, 20):
            self._registar_diagnostico_audio(info["ciclos"])
        if info["ciclos"] > 24:
            self._audio_pendente = None
            return
        if info["ciclos"] % 2 == 0:
            return
        p = self._vlc_player
        try:
            p.audio_set_mute(False)
            p.audio_set_volume(info["vol"])
            if p.audio_get_track() == -1:   # faixa de áudio desligada
                faixas = p.audio_get_track_description() or []
                if len(faixas) > 1:         # a 1.ª é "Desativar"
                    p.audio_set_track(faixas[1][0])
        except Exception:
            pass

    def _saltar_relativo(self, delta_ms):
        tempos = self._tempos_player()
        if not tempos:
            return
        pos, dur, pode_saltar = tempos
        if not pode_saltar or dur <= 0:
            return
        try:
            self._vlc_player.set_time(int(max(0, min(dur - 1000, pos + delta_ms))))
        except Exception:
            pass


# ==========================
# PÁGINA PLACEHOLDER (Fase 2: Testes, Listas, Servidor, Configurações,
# Canais Mortos, Canais Excluídos, Proxies)
# ==========================

class PontesSinais(QObject):
    """Ponte entre as callbacks do core (que correm numa thread de trabalho)
    e a UI (que só pode ser tocada na thread principal). O core chama métodos
    normais (log/progresso/status); aqui convertemo-los em sinais Qt, que o
    Qt entrega em segurança à thread principal."""
    log = Signal(str)
    progresso = Signal(int)
    estado_servidor = Signal(str, bool)
    terminou = Signal()


class Tarefa(QThread):
    """Corre uma função do core em segundo plano, para não congelar a janela
    durante testes/reprocessamentos (que demoram). Emite `terminou` no fim."""
    def __init__(self, funcao, pontes, parent=None):
        super().__init__(parent)
        self._funcao = funcao
        self._pontes = pontes

    def run(self):
        try:
            self._funcao()
        except Exception as e:
            self._pontes.log.emit(f"[ERRO] {e}")
        finally:
            self._pontes.terminou.emit()


# ==========================
# HELPERS PARTILHADOS PELAS PÁGINAS DA FASE 2
# ==========================

def criar_titulo(texto):
    titulo = QLabel(texto)
    titulo.setObjectName("TituloPagina")
    return titulo


def criar_legenda(texto):
    legenda = QLabel(texto)
    legenda.setWordWrap(True)
    legenda.setStyleSheet(f"color: {COR_TEXTO_FRACO}; font-size: 9pt;")
    return legenda


def nome_canal_de(canal):
    extinf = canal.get("extinf", "") or ""
    return extinf.split(",", 1)[1].strip() if "," in extinf else (extinf or "(sem nome)")


class _ModeloNomes(QAbstractTableModel):
    def __init__(self, canais):
        super().__init__()
        self._canais = canais

    def rowCount(self, parent=QModelIndex()):
        return len(self._canais)

    def columnCount(self, parent=QModelIndex()):
        return 1

    def headerData(self, secao, orientacao, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientacao == Qt.Horizontal:
            return "Canal"
        return None

    def data(self, index, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and index.isValid():
            return nome_canal_de(self._canais[index.row()])
        return None


class TabelaSimplesNomes(QTableView):
    """Tabela de uma só coluna (nome do canal) usada nas páginas de Canais
    Mortos e Excluídos. Guarda a url de cada canal para as ações."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(28)
        self._canais = []

    def definir_canais(self, canais):
        self._canais = canais
        self.setModel(_ModeloNomes(canais))
        self.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)

    def urls_selecionadas(self):
        linhas = self.selectionModel().selectedRows() if self.selectionModel() else []
        return [self._canais[l.row()]["url"] for l in linhas]


# ==========================
# PÁGINA: TESTES
# ==========================

class PaginaTestes(QWidget):
    def __init__(self, core, janela, parent=None):
        super().__init__(parent)
        self.core = core
        self.janela = janela
        self._construir()
        self.janela.pontes.log.connect(self._acrescentar_log)
        self.janela.pontes.progresso.connect(self._atualizar_progresso)

    def _construir(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)
        layout.addWidget(criar_titulo("Testes de canais"))

        botoes = [
            ("Reprocessar tudo", "BotaoPrimario", self._reprocessar_tudo),
            ("Testar lista final ativa", "", lambda: self._correr(lambda: self.core.testar_antigos(self.janela.listas_sessao))),
            ("Testar listas novas (não repete tudo)", "", lambda: self._correr(self.core.testar_novos)),
            ("Ordenar canais M3U", "", lambda: self._correr(self.core.ordenar_m3u)),
            ("Apagar TUDO (listas + canais + m3u + xmltv)", "BotaoPerigo", self._apagar_tudo),
        ]
        grelha = QGridLayout()
        grelha.setSpacing(8)
        for i, (txt, estilo, cmd) in enumerate(botoes):
            b = QPushButton(txt)
            if estilo:
                b.setObjectName(estilo)
            b.clicked.connect(cmd)
            grelha.addWidget(b, i // 2, i % 2)
        layout.addLayout(grelha)

        linha_lista = QHBoxLayout()
        linha_lista.addWidget(QLabel("Reprocessar só uma lista:"))
        self.combo_lista = QComboBox()
        self.combo_lista.setMinimumWidth(240)
        linha_lista.addWidget(self.combo_lista)
        botao_reproc_lista = QPushButton("Reprocessar esta lista")
        botao_reproc_lista.clicked.connect(self._reprocessar_uma_lista)
        linha_lista.addWidget(botao_reproc_lista)
        linha_lista.addStretch()
        layout.addLayout(linha_lista)

        self.barra = QProgressBar()
        self.barra.setValue(0)
        layout.addWidget(self.barra)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setStyleSheet(
            f"background-color: {COR_PRETO}; color: {COR_LOG_TEXTO}; "
            "font-family: Consolas, monospace; font-size: 9pt; border-radius: 6px;")
        layout.addWidget(self.log, stretch=1)

        linha_log = QHBoxLayout()
        botao_limpar = QPushButton("Limpar histórico do log")
        botao_limpar.clicked.connect(self._limpar_log)
        linha_log.addWidget(botao_limpar)
        linha_log.addWidget(criar_legenda(f"Guardado também em: {LOG_FICHEIRO}"))
        linha_log.addStretch()
        layout.addLayout(linha_log)

    def ao_abrir(self):
        listas = self.core.ver_listas()
        self._indices_lista = {}
        self.combo_lista.blockSignals(True)
        self.combo_lista.clear()
        for i, l in enumerate(listas, start=1):
            etiqueta = l.get("nome") or f"Lista {i}"
            self.combo_lista.addItem(etiqueta)
            self._indices_lista[etiqueta] = i
        self.combo_lista.blockSignals(False)
        self.log.setPlainText("\n".join(self.janela.historico_log))
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def _correr(self, funcao):
        self.barra.setValue(0)
        self.janela.correr_tarefa(funcao, ao_terminar=self._refrescar_por_genero)

    def _refrescar_por_genero(self):
        """Os testes/apagar mudam os ficheiros em disco -- a página Por género
        guarda os canais em memória, por isso tem de os reler (e as métricas
        da barra lateral atualizam-se com isso)."""
        if not os.path.exists(CANAIS_BONS_FICHEIRO) and not self.core.ver_listas():
            # tudo apagado: o filtro de sessão deixa de fazer sentido
            self.janela.listas_sessao = None
            self.janela.paginas["por_genero"]._listas_sessao = None
        self.janela.paginas["por_genero"].recarregar_dados()

    def _acrescentar_log(self, msg):
        self.log.appendPlainText(msg)

    def _atualizar_progresso(self, valor):
        self.barra.setValue(valor)

    def _limpar_log(self):
        self.janela.limpar_historico_log()
        self.log.clear()

    def _reprocessar_tudo(self):
        if self.janela.listas_sessao:
            indices = list(self.janela.listas_sessao)
        else:
            indices = list(range(1, len(self.core.ver_listas()) + 1))
        if not indices:
            QMessageBox.information(self, "Sem listas", "Não há listas para reprocessar.")
            return

        def correr():
            for indice in indices:
                self.core.reprocessar_uma_lista(indice)
        self._correr(correr)

    def _reprocessar_uma_lista(self):
        etiqueta = self.combo_lista.currentText()
        indice = self._indices_lista.get(etiqueta) if hasattr(self, "_indices_lista") else None
        if not indice:
            return
        self._correr(lambda: self.core.reprocessar_uma_lista(indice))

    def _apagar_tudo(self):
        resposta = QMessageBox.warning(
            self, "Confirmar — esta ação não tem desfazer",
            "Isto vai apagar PARA SEMPRE:\n\n"
            "• Todas as listas configuradas (listas.json)\n"
            "• Todos os canais bons, mortos e excluídos\n"
            "• Favoritos e géneros/idiomas que atribuíste\n"
            "• O lista_final.m3u, os ficheiros por género e o XMLTV\n\n"
            "Depois disto só é servido o que voltares a inserir nas listas.\n\n"
            "Tens a certeza que queres continuar?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if resposta == QMessageBox.Yes:
            self._correr(self.core.limpar_cache)


# ==========================
# PÁGINA: LISTAS
# ==========================

class DialogoFicheirosPasta(QDialog):
    """Mostra os ficheiros .m3u de uma pasta (ex: iptv-org/streams) com
    checkbox, pesquisa e 'marcar/desmarcar visíveis'."""
    def __init__(self, ficheiros, selecionados=(), parent=None):
        super().__init__(parent)
        self.setWindowTitle("Escolher ficheiros da pasta")
        self.setMinimumSize(520, 560)
        selecionados = set(selecionados)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(8)
        titulo = QLabel(f"{len(ficheiros)} ficheiros na pasta")
        titulo.setStyleSheet("font-size: 12pt; font-weight: 600;")
        layout.addWidget(titulo)
        layout.addWidget(criar_legenda(
            "Escreve no filtro (ex: pt, br, es) e usa 'Marcar visíveis'. "
            "Todos os canais dos ficheiros escolhidos entram, mesmo repetidos."))

        self.filtro = QLineEdit()
        self.filtro.setPlaceholderText("Filtrar por nome...")
        self.filtro.textChanged.connect(self._aplicar_filtro)
        layout.addWidget(self.filtro)

        self.lista = QListWidget()
        for f in ficheiros:
            valor = f.get("valor", f["nome"])
            texto = f["nome"]
            if f.get("tamanho"):
                texto += f"    ({max(1, round(f['tamanho'] / 1024))} KB)"
            item = QListWidgetItem(texto)
            item.setData(Qt.UserRole, valor)
            item.setData(Qt.UserRole + 1, f["nome"])
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if valor in selecionados else Qt.Unchecked)
            self.lista.addItem(item)
        self.lista.itemChanged.connect(lambda _i: self._atualizar_contagem())
        layout.addWidget(self.lista, stretch=1)

        linha = QHBoxLayout()
        b_marcar = QPushButton("Marcar visíveis")
        b_marcar.clicked.connect(lambda: self._definir_visiveis(Qt.Checked))
        b_desmarcar = QPushButton("Desmarcar visíveis")
        b_desmarcar.clicked.connect(lambda: self._definir_visiveis(Qt.Unchecked))
        linha.addWidget(b_marcar)
        linha.addWidget(b_desmarcar)
        linha.addStretch()
        self.contagem = QLabel("")
        self.contagem.setStyleSheet(f"color: {COR_TEXTO_SECUNDARIO};")
        linha.addWidget(self.contagem)
        layout.addLayout(linha)

        botoes = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        botoes.button(QDialogButtonBox.Ok).setText("Confirmar")
        botoes.button(QDialogButtonBox.Cancel).setText("Cancelar")
        botoes.accepted.connect(self.accept)
        botoes.rejected.connect(self.reject)
        layout.addWidget(botoes)
        self._atualizar_contagem()

    def _aplicar_filtro(self, texto):
        t = texto.strip().lower()
        for i in range(self.lista.count()):
            it = self.lista.item(i)
            it.setHidden(bool(t) and t not in it.data(Qt.UserRole + 1).lower())

    def _definir_visiveis(self, estado):
        self.lista.blockSignals(True)
        for i in range(self.lista.count()):
            it = self.lista.item(i)
            if not it.isHidden():
                it.setCheckState(estado)
        self.lista.blockSignals(False)
        self._atualizar_contagem()

    def _atualizar_contagem(self):
        self.contagem.setText(f"{len(self.escolhidos())} escolhido(s)")

    def escolhidos(self):
        return [self.lista.item(i).data(Qt.UserRole) for i in range(self.lista.count())
                if self.lista.item(i).checkState() == Qt.Checked]


class PaginaListas(QWidget):
    _pasta_pronta = Signal(object, object, object)   # (url, ficheiros|None, erro|None)
    def __init__(self, core, janela, parent=None):
        super().__init__(parent)
        self.core = core
        self.janela = janela
        self._linhas = []
        self._pendente_edicao = None   # registo a editar quando chegar a listagem
        self._construir()
        self._pasta_pronta.connect(self._ao_chegar_listagem_pasta)

    def _construir(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(8)
        layout.addWidget(criar_titulo("Gestão de listas"))
        layout.addWidget(criar_legenda(
            'Edita diretamente nos campos. Quando acabares, clica em "Guardar tudo".'))

        cabecalho = QHBoxLayout()
        for texto, peso, largura in [("URL", 3, 0), ("Nome", 2, 0), ("EPG URL", 3, 0),
                                     ("Pasta", 0, 80), ("VPN", 0, 70), ("Confiável", 0, 70), ("", 0, 34)]:
            lbl = QLabel(texto)
            lbl.setStyleSheet(f"color: {COR_TEXTO_SECUNDARIO}; font-weight: 600;")
            if peso:
                cabecalho.addWidget(lbl, stretch=peso)
            else:
                lbl.setFixedWidth(largura)
                cabecalho.addWidget(lbl)
        layout.addLayout(cabecalho)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setStyleSheet("QScrollArea { border: none; }")
        self._contentor = QWidget()
        self._layout_linhas = QVBoxLayout(self._contentor)
        self._layout_linhas.setContentsMargins(0, 0, 0, 0)
        self._layout_linhas.setSpacing(4)
        self._layout_linhas.addStretch()
        area.setWidget(self._contentor)
        layout.addWidget(area, stretch=1)

        botoes = QHBoxLayout()
        b_add = QPushButton("+ Adicionar linha")
        b_add.clicked.connect(lambda: self._adicionar_linha())
        b_pasta = QPushButton("Adicionar pasta de listas")
        ic_pasta = icone("fa5s.folder-open")
        if ic_pasta is not None:
            b_pasta.setIcon(ic_pasta)
        b_pasta.clicked.connect(self._adicionar_pasta)
        b_guardar = QPushButton("Guardar tudo")
        b_guardar.setObjectName("BotaoPrimario")
        b_guardar.clicked.connect(self._guardar)
        b_copiar = QPushButton("Copiar URLs")
        b_copiar.clicked.connect(self._copiar_urls)
        botoes.addWidget(b_add)
        botoes.addWidget(b_pasta)
        botoes.addWidget(b_guardar)
        botoes.addWidget(b_copiar)
        botoes.addStretch()
        layout.addLayout(botoes)

        self.status = QLabel("")
        self.status.setStyleSheet(f"color: {COR_SUCESSO};")
        layout.addWidget(self.status)

    # ---- pastas do GitHub ----
    def _adicionar_pasta(self):
        url, ok = QInputDialog.getText(
            self, "Adicionar pasta de listas",
            "Link de uma pasta do GitHub (com /tree/) ou de uma página-índice\n"
            "com links para ficheiros .m3u/.m3u8 (ex: https://i.mjh.nz/all/):",
            text="https://github.com/iptv-org/iptv/tree/master/streams")
        url = (url or "").strip()
        if not ok or not url:
            return
        self._pendente_edicao = None
        self._pedir_listagem(url)

    def _pedir_listagem(self, url):
        self.status.setStyleSheet(f"color: {COR_TEXTO_SECUNDARIO};")
        self.status.setText("A obter a lista de ficheiros do GitHub...")

        def trabalho():
            try:
                self._pasta_pronta.emit(url, self.core.listar_ficheiros_pasta(url), None)
            except Exception as e:
                self._pasta_pronta.emit(url, None, str(e))
        threading.Thread(target=trabalho, daemon=True).start()

    def _ao_chegar_listagem_pasta(self, url, ficheiros, erro):
        self.status.setStyleSheet(f"color: {COR_SUCESSO};")
        self.status.setText("")
        if erro or ficheiros is None:
            QMessageBox.warning(self, "Pasta do GitHub", erro or "Não foi possível ler a pasta.")
            self._pendente_edicao = None
            return
        if not ficheiros:
            QMessageBox.information(self, "Pasta do GitHub", "A pasta não tem ficheiros .m3u/.m3u8.")
            self._pendente_edicao = None
            return
        registo = self._pendente_edicao
        self._pendente_edicao = None
        atuais = registo["extra"].get("ficheiros", []) if registo else []
        dlg = DialogoFicheirosPasta(ficheiros, atuais, self)
        if dlg.exec() != QDialog.Accepted:
            return
        escolhidos = dlg.escolhidos()
        if not escolhidos:
            QMessageBox.information(self, "Pasta do GitHub", "Nenhum ficheiro escolhido.")
            return
        if registo:
            registo["extra"]["ficheiros"] = escolhidos
            registo["btn_pasta"].setText(f"📁 {len(escolhidos)}")
            registo["alterada"] = True
        else:
            tipo = self.core.tipo_de_pasta(url)
            if "iptv-org" in url:
                nome = "iptv-org streams"
            else:
                nome = urllib.parse.urlsplit(url).netloc or "Pasta de listas"
            self._adicionar_linha(url, nome,
                                  extra={"tipo": tipo, "ficheiros": escolhidos},
                                  alterada=True)
        self.status.setText(f"{len(escolhidos)} ficheiros escolhidos. Clica em \"Guardar tudo\".")

    def _editar_ficheiros(self, registo):
        self._pendente_edicao = registo
        self._pedir_listagem(registo["url"].text().strip())

    def ao_abrir(self):
        for registo in list(self._linhas):
            self._remover_linha(registo)
        self._linhas = []
        for pos, l in enumerate(self.core.ver_listas(), start=1):
            extra = ({"tipo": l["tipo"], "ficheiros": list(l.get("ficheiros", []))}
                     if l.get("tipo") in ("github_pasta", "pasta_indice") else None)
            self._adicionar_linha(l.get("url", ""), l.get("nome", ""), l.get("epg_url", ""),
                                  l.get("precisa_vpn", False), l.get("fonte_confiavel", False),
                                  extra=extra, indice_original=pos)
        self.status.setText("")

    def _adicionar_linha(self, url="", nome="", epg="", precisa_vpn=False, fonte_confiavel=False,
                         extra=None, alterada=False, indice_original=None):
        linha_widget = QWidget()
        h = QHBoxLayout(linha_widget)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        campo_url = QLineEdit(url)
        campo_nome = QLineEdit(nome)
        campo_epg = QLineEdit(epg)
        check_vpn = QCheckBox()
        check_vpn.setChecked(bool(precisa_vpn))
        check_vpn.setFixedWidth(70)
        check_confiavel = QCheckBox()
        check_confiavel.setChecked(bool(fonte_confiavel))
        check_confiavel.setFixedWidth(70)
        botao_remover = QPushButton("✕")
        botao_remover.setObjectName("BotaoPerigo")
        botao_remover.setFixedWidth(34)
        h.addWidget(campo_url, stretch=3)
        h.addWidget(campo_nome, stretch=2)
        h.addWidget(campo_epg, stretch=3)
        btn_pasta = QPushButton("")
        btn_pasta.setFixedWidth(80)
        if extra:
            btn_pasta.setText(f"📁 {len(extra.get('ficheiros', []))}")
            btn_pasta.setToolTip("Escolher que ficheiros da pasta entram")
            campo_epg.setEnabled(False)
            campo_epg.setPlaceholderText("(sem EPG nas pastas)")
        else:
            btn_pasta.setEnabled(False)
            btn_pasta.setFlat(True)
        h.addWidget(btn_pasta)
        h.addWidget(check_vpn)
        h.addWidget(check_confiavel)
        h.addWidget(botao_remover)

        registo = {"widget": linha_widget, "url": campo_url, "nome": campo_nome,
                  "epg": campo_epg, "vpn": check_vpn, "confiavel": check_confiavel,
                  "extra": dict(extra) if extra else None, "btn_pasta": btn_pasta,
                  "alterada": alterada, "indice_original": indice_original}
        if extra:
            btn_pasta.clicked.connect(lambda: self._editar_ficheiros(registo))
        botao_remover.clicked.connect(lambda: self._remover_linha(registo))
        self._layout_linhas.insertWidget(self._layout_linhas.count() - 1, linha_widget)
        self._linhas.append(registo)

    def _remover_linha(self, registo):
        registo["widget"].setParent(None)
        registo["widget"].deleteLater()
        if registo in self._linhas:
            self._linhas.remove(registo)

    def _guardar(self):
        listas_antigas = self.core.ver_listas()
        por_url = {l["url"]: l for l in listas_antigas}
        novas = []
        mapa = {}   # índice antigo -> índice novo, das listas que ficam
        for registo in self._linhas:
            url = registo["url"].text().strip()
            if not url:
                continue
            nome = registo["nome"].text().strip()
            epg = registo["epg"].text().strip()
            entrada = dict(por_url.get(url, {"added_at": time.time(), "testada": False}))
            entrada["url"] = url
            if nome:
                entrada["nome"] = nome
            else:
                entrada.pop("nome", None)
            if epg:
                entrada["epg_url"] = epg
            else:
                entrada.pop("epg_url", None)
            entrada["precisa_vpn"] = registo["vpn"].isChecked()
            entrada["fonte_confiavel"] = registo["confiavel"].isChecked()
            if registo.get("extra"):
                entrada["tipo"] = registo["extra"].get("tipo", "github_pasta")
                entrada["ficheiros"] = list(registo["extra"].get("ficheiros", []))
                entrada.pop("epg_url", None)
                if registo.get("alterada"):
                    entrada["testada"] = False   # ficheiros novos ainda por testar
                registo["alterada"] = False
            novas.append(entrada)
            if registo.get("indice_original"):
                mapa[registo["indice_original"]] = len(novas)

        # Listas removidas -> os canais delas também desaparecem (e o servidor
        # só passa a servir o que ainda está nas listas).
        antigos = set(range(1, len(listas_antigas) + 1))
        removidas = antigos - set(mapa)
        if removidas:
            n_canais = sum(1 for c in self.core.resumo_canais()["canais_bons"]
                           if c.get("lista_origem") in removidas)
            resposta = QMessageBox.question(
                self, "Remover listas",
                f"Vais remover {len(removidas)} lista(s).\n\n"
                f"Os {n_canais} canais guardados dessas listas (e os mortos/excluídos delas) "
                "também serão apagados, e o M3U deixa de os servir.\n\nContinuar?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if resposta != QMessageBox.Yes:
                return
        self.core.guardar_listas_completas(novas)
        texto = f"{len(novas)} listas guardadas."
        if removidas or any(a != b for a, b in mapa.items()):
            apagados = self.core.reindexar_canais_listas(mapa)
            texto += f" {apagados} canais das listas removidas foram apagados."
            # os índices mudaram: o filtro de sessão deixa de ser válido
            self.janela.listas_sessao = None
            pg = self.janela.paginas["por_genero"]
            pg._listas_sessao = None
            pg.recarregar_dados()
            self.ao_abrir()   # volta a numerar as linhas pelos índices novos
        self.status.setStyleSheet(f"color: {COR_SUCESSO};")
        self.status.setText(texto)

    def _copiar_urls(self):
        listas = self.core.ver_listas()
        if not listas:
            return
        QApplication.clipboard().setText("\n".join(l["url"] for l in listas))
        self.status.setText(f"Copiado! ({len(listas)} URLs)")
        QTimer.singleShot(2500, lambda: self.status.setText(""))


# ==========================
# PÁGINA: SERVIDOR
# ==========================

class PaginaServidor(QWidget):
    def __init__(self, core, janela, parent=None):
        super().__init__(parent)
        self.core = core
        self.janela = janela
        self._construir()
        self.janela.pontes.estado_servidor.connect(self._atualizar_estado_servidor)

    def _construir(self):
        area = QScrollArea(self)
        area.setWidgetResizable(True)
        area.setStyleSheet("QScrollArea { border: none; }")
        contentor = QWidget()
        area.setWidget(contentor)
        layout_externo = QVBoxLayout(self)
        layout_externo.setContentsMargins(0, 0, 0, 0)
        layout_externo.addWidget(area)

        layout = QVBoxLayout(contentor)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        layout.addWidget(criar_titulo("Servidor local IPTV"))
        botao_arrancar = QPushButton("Arrancar servidor")
        botao_arrancar.setObjectName("BotaoPrimario")
        botao_arrancar.clicked.connect(lambda: self.janela.correr_tarefa(self.core.arrancar_servidor))
        layout.addWidget(botao_arrancar)

        self.estado_servidor = QLabel("Servidor parado")
        self.estado_servidor.setStyleSheet(f"color: {COR_ERRO};")
        layout.addWidget(self.estado_servidor)

        layout.addWidget(QLabel(f"M3U:       {SERVIDOR_BASE}/m3u"))
        layout.addWidget(QLabel(f"Favoritos: {SERVIDOR_BASE}/m3u/favoritos"))
        layout.addWidget(QLabel(f"XMLTV:     {SERVIDOR_BASE}/xmltv"))

        sep = QFrame()
        sep.setObjectName("SeparadorSidebar")
        layout.addWidget(sep)

        layout.addWidget(criar_titulo("Listas por género"))
        layout.addWidget(criar_legenda(
            "Geradas automaticamente ao abrir/fechar a app — cada uma só com os "
            "canais ativos desse género (das listas escolhidas na sessão)."))

        self._caixa_generos = QVBoxLayout()
        layout.addLayout(self._caixa_generos)

        botao_gen = QPushButton("Atualizar ficheiros por género")
        botao_gen.clicked.connect(self._atualizar_generos)
        layout.addWidget(botao_gen)
        self.status_generos = QLabel("")
        self.status_generos.setStyleSheet(f"color: {COR_SUCESSO};")
        layout.addWidget(self.status_generos)

        botao_exportar = QPushButton("Exportar lista (para upload)")
        botao_exportar.clicked.connect(self._exportar)
        layout.addWidget(botao_exportar)
        botao_regenerar = QPushButton("Regenerar M3U (sem retestar)")
        botao_regenerar.clicked.connect(self._regenerar)
        layout.addWidget(botao_regenerar)
        botao_epg = QPushButton("Atualizar EPG")
        botao_epg.clicked.connect(self._atualizar_epg)
        layout.addWidget(botao_epg)

        self.status_epg = QLabel(self._texto_ultima_atualizacao_epg())
        self.status_epg.setStyleSheet(f"color: {COR_TEXTO_FRACO}; font-size: 9pt;")
        layout.addWidget(self.status_epg)
        self.status_exportar = QLabel("")
        self.status_exportar.setStyleSheet(f"color: {COR_TEXTO_SECUNDARIO};")
        layout.addWidget(self.status_exportar)

        layout.addStretch()

    def ao_abrir(self):
        self._preencher_generos()
        self.status_epg.setText(self._texto_ultima_atualizacao_epg())

    def _preencher_generos(self):
        while self._caixa_generos.count():
            item = self._caixa_generos.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        generos = self.core.ver_generos_disponiveis()
        if not generos:
            self._caixa_generos.addWidget(criar_legenda(
                'Ainda não há géneros gerados — clica em "Atualizar ficheiros por género".'))
            return
        for genero in generos:
            url = f"{SERVIDOR_BASE}/m3u/genero/{urllib.parse.quote(genero)}"
            lbl = QLabel(f"<b>{genero}:</b>  {url}")
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self._caixa_generos.addWidget(lbl)

    def _atualizar_estado_servidor(self, msg, ok):
        self.estado_servidor.setText(msg)
        self.estado_servidor.setStyleSheet(f"color: {COR_SUCESSO if ok else COR_ERRO};")

    def _atualizar_generos(self):
        pg = self.janela.paginas["por_genero"]
        canais = pg._canais_completos or self.core.resumo_canais()["canais_bons"]
        self.status_generos.setText("A atualizar...")
        self.janela.correr_tarefa(lambda: self.core.gerar_m3u_por_genero(canais),
                                  ao_terminar=self._generos_atualizados)

    def _generos_atualizados(self):
        self._preencher_generos()
        self.status_generos.setText("Ficheiros por género atualizados.")

    def _exportar(self):
        caminhos = self.core.exportar_lista_final()
        if caminhos:
            self.status_exportar.setText(f"Exportado: {caminhos[0]}")
            self.status_exportar.setStyleSheet(f"color: {COR_SUCESSO};")
        else:
            self.status_exportar.setText("Nada para exportar — corre um teste primeiro.")
            self.status_exportar.setStyleSheet(f"color: {COR_ERRO};")

    def _regenerar(self):
        ok = self.core.regenerar_m3u()
        if ok:
            self.status_exportar.setText("M3U regenerado (ver log em Testes).")
            self.status_exportar.setStyleSheet(f"color: {COR_SUCESSO};")
        else:
            self.status_exportar.setText("Nada para regenerar — corre um teste primeiro.")
            self.status_exportar.setStyleSheet(f"color: {COR_ERRO};")

    def _texto_ultima_atualizacao_epg(self):
        caminho = "epg_final.xml"
        if os.path.exists(caminho):
            ts = os.path.getmtime(caminho)
            return f"Última atualização do EPG: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))}"
        return "EPG ainda não foi atualizado."

    def _atualizar_epg(self):
        self.status_epg.setText("A atualizar EPG... (ver log em Testes)")
        self.janela.correr_tarefa(self.core.atualizar_epg,
                                  ao_terminar=lambda: self.status_epg.setText(self._texto_ultima_atualizacao_epg()))


# ==========================
# PÁGINA: CONFIGURAÇÕES
# ==========================

class PaginaConfiguracoes(QWidget):
    def __init__(self, core, janela, parent=None):
        super().__init__(parent)
        self.core = core
        self.janela = janela
        self._construir()

    def _construir(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)
        layout.addWidget(criar_titulo("Configurações"))

        form = QGridLayout()
        form.setSpacing(8)
        form.addWidget(QLabel("Threads"), 0, 0)
        self.spin_threads = QSpinBox()
        self.spin_threads.setRange(1, 200)
        form.addWidget(self.spin_threads, 0, 1)
        form.addWidget(QLabel("Timeout (s)"), 1, 0)
        self.spin_timeout = QSpinBox()
        self.spin_timeout.setRange(1, 120)
        form.addWidget(self.spin_timeout, 1, 1)
        form.setColumnStretch(2, 1)
        layout.addLayout(form)

        botao = QPushButton("Guardar configurações")
        botao.setObjectName("BotaoPrimario")
        botao.clicked.connect(self._guardar)
        layout.addWidget(botao)
        self.status = QLabel("")
        self.status.setStyleSheet(f"color: {COR_SUCESSO};")
        layout.addWidget(self.status)
        layout.addStretch()

    def ao_abrir(self):
        self.spin_threads.setValue(int(self.core.cfg.get("threads", 20)))
        self.spin_timeout.setValue(int(self.core.cfg.get("timeout", 10)))
        self.status.setText("")

    def _guardar(self):
        self.core.cfg["threads"] = self.spin_threads.value()
        self.core.cfg["timeout"] = self.spin_timeout.value()
        self.core.save_config()
        self.status.setText("Configurações guardadas.")


# ==========================
# PÁGINA: CANAIS MORTOS
# ==========================

class PaginaCanaisMortos(QWidget):
    def __init__(self, core, janela, parent=None):
        super().__init__(parent)
        self.core = core
        self.janela = janela
        self._construir()

    def _construir(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)
        layout.addWidget(criar_titulo("Canais mortos"))
        self.legenda = criar_legenda("")
        layout.addWidget(self.legenda)

        self.tabela = TabelaSimplesNomes()
        layout.addWidget(self.tabela, stretch=1)

        botoes = QHBoxLayout()
        b_todos = QPushButton("Selecionar todos")
        b_todos.clicked.connect(lambda: self.tabela.selectAll())
        b_limpar = QPushButton("Limpar seleção")
        b_limpar.clicked.connect(lambda: self.tabela.clearSelection())
        b_apagar = QPushButton("Apagar selecionados")
        b_apagar.setObjectName("BotaoPerigo")
        b_apagar.clicked.connect(self._apagar)
        botoes.addWidget(b_todos)
        botoes.addWidget(b_limpar)
        botoes.addWidget(b_apagar)
        botoes.addStretch()
        layout.addLayout(botoes)

    def ao_abrir(self):
        mortos = self.core.resumo_canais()["canais_mortos"]
        self.tabela.definir_canais(mortos)
        self.legenda.setText(f"{len(mortos)} canal(is) morto(s)")

    def _apagar(self):
        urls = self.tabela.urls_selecionadas()
        if not urls:
            return
        self.core.remover_canais_mortos(urls)
        self.ao_abrir()


# ==========================
# PÁGINA: CANAIS EXCLUÍDOS
# ==========================

class PaginaCanaisExcluidos(QWidget):
    def __init__(self, core, janela, parent=None):
        super().__init__(parent)
        self.core = core
        self.janela = janela
        self._construir()

    def _construir(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)
        layout.addWidget(criar_titulo("Canais excluídos"))
        self.legenda = criar_legenda("")
        layout.addWidget(self.legenda)

        self.tabela = TabelaSimplesNomes()
        layout.addWidget(self.tabela, stretch=1)

        botoes = QHBoxLayout()
        b_todos = QPushButton("Selecionar todos")
        b_todos.clicked.connect(lambda: self.tabela.selectAll())
        b_limpar = QPushButton("Limpar seleção")
        b_limpar.clicked.connect(lambda: self.tabela.clearSelection())
        b_restaurar = QPushButton("Restaurar selecionados")
        b_restaurar.setObjectName("BotaoPrimario")
        b_restaurar.clicked.connect(self._restaurar)
        botoes.addWidget(b_todos)
        botoes.addWidget(b_limpar)
        botoes.addWidget(b_restaurar)
        botoes.addStretch()
        layout.addLayout(botoes)

    def ao_abrir(self):
        excluidos = self.core.ver_excluidos()
        self.tabela.definir_canais(excluidos)
        self.legenda.setText(
            f'{len(excluidos)} canal(is) excluído(s) — nunca aparecem em "Por Género" '
            "nem voltam num reprocessamento, até restaurares aqui.")

    def _restaurar(self):
        urls = self.tabela.urls_selecionadas()
        if not urls:
            return
        self.core.restaurar_canais_excluidos(urls)
        self.ao_abrir()


# ==========================
# PÁGINA: PROXIES
# ==========================

class PaginaProxies(QWidget):
    def __init__(self, core, janela, parent=None):
        super().__init__(parent)
        self.core = core
        self.janela = janela
        self._linhas = []
        self._construir()

    def _construir(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(8)
        layout.addWidget(criar_titulo("Listas de proxies"))
        layout.addWidget(criar_legenda(
            "Cada entrada é só um LINK para uma lista de proxies (ex: por país) — nunca "
            "guardamos os proxies em si, vamos sempre buscar a versão mais recente quando "
            "testares (são gratuitos e públicos, mudam constantemente)."))

        cabecalho = QHBoxLayout()
        lbl_nome = QLabel("Nome")
        lbl_nome.setStyleSheet(f"color: {COR_TEXTO_SECUNDARIO}; font-weight: 600;")
        lbl_url = QLabel("URL da lista")
        lbl_url.setStyleSheet(f"color: {COR_TEXTO_SECUNDARIO}; font-weight: 600;")
        cabecalho.addWidget(lbl_nome, stretch=1)
        cabecalho.addWidget(lbl_url, stretch=3)
        cabecalho.addSpacing(40)
        layout.addLayout(cabecalho)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setStyleSheet("QScrollArea { border: none; }")
        self._contentor = QWidget()
        self._layout_linhas = QVBoxLayout(self._contentor)
        self._layout_linhas.setContentsMargins(0, 0, 0, 0)
        self._layout_linhas.setSpacing(4)
        self._layout_linhas.addStretch()
        area.setWidget(self._contentor)
        layout.addWidget(area, stretch=1)

        botoes = QHBoxLayout()
        b_add = QPushButton("+ Adicionar linha")
        b_add.clicked.connect(lambda: self._adicionar_linha())
        b_guardar = QPushButton("Guardar tudo")
        b_guardar.setObjectName("BotaoPrimario")
        b_guardar.clicked.connect(self._guardar)
        botoes.addWidget(b_add)
        botoes.addWidget(b_guardar)
        botoes.addStretch()
        layout.addLayout(botoes)

        self.status = QLabel("")
        self.status.setStyleSheet(f"color: {COR_SUCESSO};")
        layout.addWidget(self.status)

    def ao_abrir(self):
        for registo in list(self._linhas):
            self._remover_linha(registo)
        self._linhas = []
        for p in self.core.ver_proxies():
            self._adicionar_linha(p.get("nome", ""), p.get("url", ""))
        self.status.setText("")

    def _adicionar_linha(self, nome="", url=""):
        linha_widget = QWidget()
        h = QHBoxLayout(linha_widget)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        campo_nome = QLineEdit(nome)
        campo_url = QLineEdit(url)
        botao_remover = QPushButton("✕")
        botao_remover.setObjectName("BotaoPerigo")
        botao_remover.setFixedWidth(34)
        h.addWidget(campo_nome, stretch=1)
        h.addWidget(campo_url, stretch=3)
        h.addWidget(botao_remover)
        registo = {"widget": linha_widget, "nome": campo_nome, "url": campo_url}
        botao_remover.clicked.connect(lambda: self._remover_linha(registo))
        self._layout_linhas.insertWidget(self._layout_linhas.count() - 1, linha_widget)
        self._linhas.append(registo)

    def _remover_linha(self, registo):
        registo["widget"].setParent(None)
        registo["widget"].deleteLater()
        if registo in self._linhas:
            self._linhas.remove(registo)

    def _guardar(self):
        novas = []
        for registo in self._linhas:
            url = registo["url"].text().strip()
            if not url:
                continue
            novas.append({"nome": registo["nome"].text().strip(), "url": url})
        self.core.guardar_proxies(novas)
        self.status.setText(f"{len(novas)} listas de proxies guardadas.")


# ==========================
# PÁGINA: ORGANIZAR CANAIS
# ==========================

class PaginaOrganizarCanais(QWidget):
    """Quadro tipo Kanban: uma coluna por género, lado a lado, cada uma com
    scroll vertical própria. Pensada para reorganizar rapidamente -- ver
    tudo de uma vez, sem a densidade da tabela "Por Género" (sem latência,
    EPG, etc., e sem o player a ocupar espaço).

    Cada coluna é um QListWidget (itens nativos leves do Qt, os mesmos que
    sustentam listas com milhares de entradas sem abrandar) -- a primeira
    versão criava um QWidget+QPushButton por canal, o que com milhares de
    canais demorava vários segundos a construir e a app parecia "não
    responder". Mover um canal é por duplo-clique (mesmo gesto já usado na
    tabela "Por Género" para editar género/idioma)."""
    LARGURA_COLUNA = 250

    def __init__(self, core, janela, parent=None):
        super().__init__(parent)
        self.core = core
        self.janela = janela
        self._canais = []
        self._canal_por_url = {}  # url -> dict do canal (referência real, ver nota abaixo)
        self._colunas = {}  # género -> {label_cabecalho, lista_widget, total}
        self._construir()

    def _construir(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)
        layout.addWidget(criar_titulo("Organizar canais"))
        layout.addWidget(criar_legenda(
            'Uma coluna por género, lado a lado -- visão geral sem a densidade da tabela '
            'normal. Duplo-clique move um canal sozinho; com Ctrl/Shift+clique selecionas '
            'vários (dentro da mesma coluna) para mover ou apagar de uma vez.'))

        self.campo_busca = QLineEdit()
        self.campo_busca.setPlaceholderText("Procurar canal em todas as colunas...")
        self.campo_busca.textChanged.connect(self._filtrar)
        layout.addWidget(self.campo_busca)

        linha_acoes = QHBoxLayout()
        self.label_selecao = QLabel("Nenhum canal selecionado")
        self.label_selecao.setStyleSheet(f"color: {COR_TEXTO_FRACO}; font-size: 9pt;")
        linha_acoes.addWidget(self.label_selecao)
        linha_acoes.addStretch()
        self.botao_mover_selecionados = QPushButton("Mover selecionados")
        self.botao_mover_selecionados.setEnabled(False)
        self.botao_mover_selecionados.clicked.connect(self._mover_selecionados)
        self.botao_apagar_selecionados = QPushButton("Apagar selecionados")
        self.botao_apagar_selecionados.setObjectName("BotaoPerigo")
        self.botao_apagar_selecionados.setEnabled(False)
        self.botao_apagar_selecionados.clicked.connect(self._apagar_selecionados)
        linha_acoes.addWidget(self.botao_mover_selecionados)
        linha_acoes.addWidget(self.botao_apagar_selecionados)
        layout.addLayout(linha_acoes)

        self._area_board = QScrollArea()
        self._area_board.setWidgetResizable(True)
        self._area_board.setStyleSheet("QScrollArea { border: none; }")
        self._board = QWidget()
        self._layout_board = QHBoxLayout(self._board)
        self._layout_board.setContentsMargins(0, 0, 0, 0)
        self._layout_board.setSpacing(10)
        self._layout_board.setAlignment(Qt.AlignLeft)
        self._area_board.setWidget(self._board)
        layout.addWidget(self._area_board, stretch=1)

    def ao_abrir(self):
        pg = self.janela.paginas["por_genero"]
        self._canais = pg._canais_completos or self.core.resumo_canais()["canais_bons"]
        self.campo_busca.blockSignals(True)
        self.campo_busca.clear()
        self.campo_busca.blockSignals(False)
        self._reconstruir_board()

    def _genero_de(self, canal):
        # usa o mesmo override "_genero_display" que a página Por Género --
        # permite refletir uma mudança feita aqui sem precisar de reler tudo
        # do disco antes da próxima visita a esta página
        return canal.get("_genero_display") or detetar_genero(canal.get("extinf", "")) or GENERO_OUTROS

    def _reconstruir_board(self):
        while self._layout_board.count():
            item = self._layout_board.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._colunas = {}
        self._canal_por_url = {c["url"]: c for c in self._canais}

        agrupado = {}
        for c in self._canais:
            agrupado.setdefault(self._genero_de(c), []).append(c)

        generos_ordenados = sorted(agrupado.keys(), key=lambda g: (g == GENERO_OUTROS, g.lower()))
        for genero in generos_ordenados:
            self._layout_board.addWidget(self._criar_coluna(genero, agrupado[genero]))
        self._layout_board.addStretch()
        self._atualizar_barra_selecao()

    def _criar_coluna(self, genero, canais):
        frame = QFrame()
        frame.setFixedWidth(self.LARGURA_COLUNA)
        frame.setStyleSheet(f"background-color: {COR_FUNDO_CARD}; border-radius: 10px;")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        label_cabecalho = QLabel(f"{genero}  ({len(canais)})")
        label_cabecalho.setStyleSheet(f"color: {COR_TEXTO}; font-weight: 600; font-size: 10pt;")
        layout.addWidget(label_cabecalho)

        lista_widget = QListWidget()
        lista_widget.setStyleSheet("border: none; background: transparent;")
        lista_widget.setTextElideMode(Qt.ElideRight)
        lista_widget.setUniformItemSizes(True)  # mais rápido a desenhar listas longas
        lista_widget.setSelectionMode(QAbstractItemView.ExtendedSelection)  # Ctrl/Shift+clique
        for c in canais:
            nome = nome_com_idioma(c)
            item = QListWidgetItem(nome)
            item.setToolTip(nome)
            # IMPORTANTE: guardamos só o URL (string), não o dict do canal --
            # o Qt faz uma CÓPIA do objeto Python ao guardá-lo num item via
            # setData/data(), por isso mutar o dict devolvido por data() não
            # teria efeito no self._canais real (o canal "não se movia" até
            # sair e voltar a entrar na página). Strings não têm este
            # problema; usamos self._canal_por_url para ir buscar o objeto
            # real a partir do URL.
            item.setData(Qt.UserRole, c["url"])
            lista_widget.addItem(item)
        lista_widget.itemDoubleClicked.connect(
            lambda item, g=genero: self._mover_canal(item.data(Qt.UserRole), g))
        # ao clicar numa coluna, limpa a seleção nas outras -- sem isto,
        # selecionar um canal em cada coluna deixava vários "selecionados"
        # ao mesmo tempo, o que não fazia sentido (só uma ação de cada vez).
        lista_widget.itemClicked.connect(lambda _item, lw=lista_widget: self._limpar_outras_selecoes(lw))
        lista_widget.itemSelectionChanged.connect(self._atualizar_barra_selecao)
        layout.addWidget(lista_widget, stretch=1)

        self._colunas[genero] = {"label_cabecalho": label_cabecalho,
                                 "lista_widget": lista_widget, "total": len(canais)}
        return frame

    def _limpar_outras_selecoes(self, lista_atual):
        for info in self._colunas.values():
            lw = info["lista_widget"]
            if lw is not lista_atual:
                lw.clearSelection()

    def _urls_selecionados(self):
        urls = []
        for info in self._colunas.values():
            urls.extend(item.data(Qt.UserRole) for item in info["lista_widget"].selectedItems())
        return urls

    def _atualizar_barra_selecao(self):
        total = len(self._urls_selecionados())
        self.label_selecao.setText(f"{total} canal(is) selecionado(s)" if total else "Nenhum canal selecionado")
        self.botao_mover_selecionados.setEnabled(total > 0)
        self.botao_apagar_selecionados.setEnabled(total > 0)

    def _mover_selecionados(self):
        urls = self._urls_selecionados()
        if not urls:
            return
        opcoes = sorted(self._colunas.keys())
        novo, ok = QInputDialog.getItem(
            self, "Mover canais selecionados",
            f"Mover {len(urls)} canal(is) selecionado(s) para que género?\n"
            "(Escreve um nome novo para criar um género.)",
            opcoes, 0, editable=True)
        if not ok or not novo.strip():
            return
        resultado = self.core.definir_genero_varios_canais(urls, novo.strip())
        if not resultado:
            return
        for url in urls:
            canal = self._canal_por_url.get(url)
            if canal:
                canal["_genero_display"] = resultado
        self._reconstruir_board()
        self._filtrar()
        # mantém "Por Género" sincronizada (reaproveita o EPG já em cache)
        self.janela.paginas["por_genero"].recarregar_dados()

    def _apagar_selecionados(self):
        urls = self._urls_selecionados()
        if not urls:
            return
        resposta = QMessageBox.question(
            self, "Confirmar remoção",
            f"Apagar {len(urls)} canal(is) selecionado(s)?\n\n"
            "Ficam fora de \"Por Género\" e de qualquer reprocessamento (não voltam "
            "sozinhos, mesmo com \"Reprocessar tudo\") até os restaurares em "
            "\"Canais Excluídos\", na barra lateral.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if resposta != QMessageBox.Yes:
            return
        self.core.apagar_canais_bons(urls)
        urls_removidos = set(urls)
        self._canais = [c for c in self._canais if c["url"] not in urls_removidos]
        self._reconstruir_board()
        self._filtrar()
        self.janela.paginas["por_genero"].recarregar_dados()

    def _mover_canal(self, url, genero_atual):
        canal = self._canal_por_url.get(url)
        if not canal:
            return
        opcoes = sorted(self._colunas.keys())
        indice_atual = opcoes.index(genero_atual) if genero_atual in opcoes else 0
        nome = nome_canal_de(canal)
        novo, ok = QInputDialog.getItem(
            self, "Mover canal", f'Mover "{nome}" para que género?\n'
            "(Escreve um nome novo para criar um género.)",
            opcoes, indice_atual, editable=True)
        if not ok or not novo.strip():
            return
        resultado = self.core.definir_genero_canal(canal["url"], novo.strip())
        if not resultado:
            return
        canal["_genero_display"] = resultado
        self._reconstruir_board()
        self._filtrar()
        # mantém "Por Género" sincronizada para a próxima vez que a abrires
        # (reaproveita o EPG já em cache -- não bloqueia, não reparseia XML)
        self.janela.paginas["por_genero"].recarregar_dados()

    def _filtrar(self):
        termo = self.campo_busca.text().strip().lower()
        for genero, info in self._colunas.items():
            lista_widget = info["lista_widget"]
            visiveis = 0
            for i in range(lista_widget.count()):
                item = lista_widget.item(i)
                mostrar = (not termo) or (termo in item.text().lower())
                item.setHidden(not mostrar)
                visiveis += int(mostrar)
            sufixo = f"({visiveis}/{info['total']})" if termo else f"({info['total']})"
            info["label_cabecalho"].setText(f"{genero}  {sufixo}")


# ==========================
# PÁGINA: GÉNEROS NA M3U
# ==========================

class PaginaGenerosM3U(QWidget):
    """Checklist de géneros para escolher quais aparecem na /m3u principal.
    Desmarcar um género tira-o do lista_final.m3u (mas os canais continuam
    na app e nos ficheiros por género). Ao guardar, regenera a /m3u."""
    def __init__(self, core, janela, parent=None):
        super().__init__(parent)
        self.core = core
        self.janela = janela
        self._checks = {}
        self._construir()

    def _construir(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(8)
        layout.addWidget(criar_titulo("Géneros na M3U principal"))
        layout.addWidget(criar_legenda(
            f"Os géneros marcados aparecem na lista principal ({SERVIDOR_BASE}/m3u). "
            "Desmarca os que não queres lá (ex: Adultos) — os canais continuam na app "
            "e nas listas por género, só saem da M3U principal. Ao guardar, a M3U é "
            "regenerada na hora."))

        linha_sel = QHBoxLayout()
        b_todos = QPushButton("Marcar todos")
        b_todos.clicked.connect(lambda: [c.setChecked(True) for c in self._checks.values()])
        b_limpar = QPushButton("Desmarcar todos")
        b_limpar.clicked.connect(lambda: [c.setChecked(False) for c in self._checks.values()])
        linha_sel.addWidget(b_todos)
        linha_sel.addWidget(b_limpar)
        linha_sel.addStretch()
        layout.addLayout(linha_sel)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setStyleSheet("QScrollArea { border: none; }")
        self._contentor = QWidget()
        self._layout_checks = QVBoxLayout(self._contentor)
        self._layout_checks.setContentsMargins(0, 0, 0, 0)
        self._layout_checks.setSpacing(4)
        self._layout_checks.addStretch()
        area.setWidget(self._contentor)
        layout.addWidget(area, stretch=1)

        botoes = QHBoxLayout()
        b_guardar = QPushButton("Guardar e regenerar M3U")
        b_guardar.setObjectName("BotaoPrimario")
        b_guardar.clicked.connect(self._guardar)
        botoes.addWidget(b_guardar)
        botoes.addStretch()
        layout.addLayout(botoes)

        self.status = QLabel("")
        self.status.setStyleSheet(f"color: {COR_SUCESSO};")
        layout.addWidget(self.status)

    def ao_abrir(self):
        # géneros vêm da mesma fonte que a página Por Género -> ficam alinhados
        pg = self.janela.paginas["por_genero"]
        canais = pg._canais_completos or self.core.resumo_canais()["canais_bons"]
        generos = sorted({(detetar_genero(c.get("extinf", "")) or GENERO_OUTROS) for c in canais})
        excluidos = set(self.core.ver_generos_excluidos_m3u())

        # limpar checks antigos
        for check in list(self._checks.values()):
            check.setParent(None)
            check.deleteLater()
        self._checks = {}

        for genero in generos:
            check = QCheckBox(genero)
            check.setChecked(genero not in excluidos)  # marcado = aparece na M3U
            self._layout_checks.insertWidget(self._layout_checks.count() - 1, check)
            self._checks[genero] = check
        self.status.setText("")

    def _guardar(self):
        excluidos = [g for g, c in self._checks.items() if not c.isChecked()]
        self.core.guardar_generos_excluidos_m3u(excluidos)
        ok = self.core.regenerar_m3u()
        if ok:
            if excluidos:
                self.status.setText(
                    f"Guardado. {len(excluidos)} género(s) fora da M3U: {', '.join(excluidos)}.")
            else:
                self.status.setText("Guardado. Todos os géneros aparecem na M3U.")
        else:
            self.status.setText("Guardado, mas ainda não há canais para gerar a M3U "
                                "(corre um teste primeiro).")
            self.status.setStyleSheet(f"color: {COR_AVISO};")


# ==========================
# DIÁLOGO: ESCOLHER LISTAS NO ARRANQUE
# ==========================

class DialogoSelecaoListas(QDialog):
    """Uma checkbox por lista, todas marcadas por defeito (manter o
    comportamento de "carregar tudo" se não tocares em nada). Em Qt, exec()
    devolve Accepted/Rejected; lemos os índices escolhidos via indices()."""
    def __init__(self, listas, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Escolher listas a carregar")
        self.setMinimumWidth(460)
        self._checks = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(8)

        titulo = QLabel("Quais listas queres carregar nesta sessão?")
        titulo.setStyleSheet("font-size: 12pt; font-weight: 600;")
        layout.addWidget(titulo)
        layout.addWidget(criar_legenda("Menos listas escolhidas = arranque mais rápido."))

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setStyleSheet("QScrollArea { border: none; }")
        contentor = QWidget()
        layout_checks = QVBoxLayout(contentor)
        layout_checks.setContentsMargins(0, 0, 0, 0)
        layout_checks.setSpacing(4)
        for i, l in enumerate(listas, start=1):
            nome = l.get("nome") or f"Lista {i}"
            check = QCheckBox(nome)
            check.setChecked(True)
            layout_checks.addWidget(check)
            self._checks[i] = check
        layout_checks.addStretch()
        area.setWidget(contentor)
        area.setMinimumHeight(280)
        layout.addWidget(area)

        linha_sel = QHBoxLayout()
        b_todas = QPushButton("Selecionar todas")
        b_todas.clicked.connect(lambda: [c.setChecked(True) for c in self._checks.values()])
        b_limpar = QPushButton("Limpar seleção")
        b_limpar.clicked.connect(lambda: [c.setChecked(False) for c in self._checks.values()])
        linha_sel.addWidget(b_todas)
        linha_sel.addWidget(b_limpar)
        linha_sel.addStretch()
        layout.addLayout(linha_sel)

        botoes = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        botoes.button(QDialogButtonBox.Ok).setText("Continuar")
        botoes.button(QDialogButtonBox.Cancel).setText("Cancelar")
        botoes.accepted.connect(self.accept)
        botoes.rejected.connect(self.reject)
        layout.addWidget(botoes)

    def indices(self):
        return [i for i, c in self._checks.items() if c.isChecked()]


# ==========================
# JANELA PRINCIPAL
# ==========================

ITENS_MENU = [
    ("Por género", "por_genero", "fa5s.th-large"),
    ("Organizar canais", "organizar", "fa5s.columns"),
    ("Testes", "testes", "fa5s.heartbeat"),
    ("Listas", "listas", "fa5s.list"),
    ("Servidor", "servidor", "fa5s.network-wired"),
    ("Géneros na M3U", "generos_m3u", "fa5s.filter"),
    ("Configurações", "config", "fa5s.sliders-h"),
    ("Canais mortos", "mortos", "fa5s.skull"),
    ("Canais excluídos", "excluidos", "fa5s.ban"),
    ("Proxies", "proxies", "fa5s.globe"),
]


class JanelaPrincipal(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("IPTV Manager")
        self.resize(1320, 780)
        self.core = IPTVCore()

        # Pontes core->UI (ver classe PontesSinais) + estado partilhado
        self.pontes = PontesSinais()
        self.core.log_callback = self.pontes.log.emit
        self.core.progress_callback = self.pontes.progresso.emit
        self.core.status_callback = lambda msg, ok=True: self.pontes.estado_servidor.emit(msg, ok)
        self.historico_log = []
        self.listas_sessao = None  # None = todas as listas; ou um set de índices
        self._tarefa = None        # QThread em curso (uma de cada vez)
        self._ao_terminar_callback = None  # callback da tarefa atual, ver correr_tarefa()

        self.pontes.log.connect(self._registar_log)
        # ligado UMA ÚNICA VEZ -- desligar/religar isto a cada tarefa (como
        # fazíamos antes) dava um aviso do PySide na primeira tarefa de
        # sempre (tentar desligar um sinal que ainda não tinha nada ligado).
        self.pontes.terminou.connect(self._quando_tarefa_termina)

        # Regeneração automática diária da M3U -- corre em segundo plano
        # (thread), por isso não congela a UI. Só regenera se já houver uma
        # M3U em disco (ou seja, se já tiver sido feito pelo menos um teste).
        # 24h em ms = 24 * 60 * 60 * 1000
        self._timer_regenerar_m3u = QTimer(self)
        self._timer_regenerar_m3u.timeout.connect(self._regenerar_m3u_auto)
        self._timer_regenerar_m3u.start(24 * 60 * 60 * 1000)

        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(self._construir_sidebar())

        # As páginas recebem uma referência à janela (para correr tarefas,
        # ler/escrever o log, e saber a sessão atual) -- evita duplicar essa
        # lógica em cada página.
        self.pilha = QStackedWidget()
        self.paginas = {
            "por_genero": PaginaPorGenero(self.core),
            "organizar": PaginaOrganizarCanais(self.core, self),
            "testes": PaginaTestes(self.core, self),
            "listas": PaginaListas(self.core, self),
            "servidor": PaginaServidor(self.core, self),
            "generos_m3u": PaginaGenerosM3U(self.core, self),
            "config": PaginaConfiguracoes(self.core, self),
            "mortos": PaginaCanaisMortos(self.core, self),
            "excluidos": PaginaCanaisExcluidos(self.core, self),
            "proxies": PaginaProxies(self.core, self),
        }
        for pagina in self.paginas.values():
            self.pilha.addWidget(pagina)
        layout.addWidget(self.pilha, stretch=1)

        # métricas da página Por Género -> painel no fundo da sidebar
        self.paginas["por_genero"].metricas_mudaram.connect(self._atualizar_metricas_sidebar)

        self.botoes_nav[0].setChecked(True)
        self.pilha.setCurrentWidget(self.paginas["por_genero"])

    # ---------- tarefas em segundo plano ----------

    def correr_tarefa(self, funcao, ao_terminar=None):
        """Corre `funcao` (uma chamada ao core) numa thread, para não congelar
        a janela. `ao_terminar` (opcional) corre na thread principal quando
        acabar -- útil para refrescar uma página. Só deixa uma tarefa de cada
        vez (evita dois testes a escrever nos mesmos ficheiros)."""
        if self._tarefa and self._tarefa.isRunning():
            QMessageBox.information(
                self, "Tarefa em curso",
                "Já está uma tarefa a correr. Espera que termine antes de iniciar outra.")
            return
        self._ao_terminar_callback = ao_terminar
        self._tarefa = Tarefa(funcao, self.pontes)
        self._tarefa.start()

    def _regenerar_m3u_auto(self):
        """Corre automaticamente a cada 24h -- regenera o lista_final.m3u a
        partir do canais_bons.json já em disco (não volta a testar streams,
        só reescreve o ficheiro). Garante que a M3U servida ao TiviMate
        reflete sempre o estado atual (favoritos, géneros editados, etc.)
        sem precisar de nenhuma ação manual."""
        import os
        if not os.path.exists("lista_final.m3u"):
            return  # ainda não há M3U -- não há nada para regenerar
        self.correr_tarefa(
            self.core.regenerar_m3u,
            ao_terminar=lambda: self._registar_log("[Auto] M3U regenerada automaticamente.")
        )

    def _quando_tarefa_termina(self):
        callback, self._ao_terminar_callback = self._ao_terminar_callback, None
        if callback:
            callback()

    def _registar_log(self, msg):
        self.historico_log.append(msg)
        try:
            with open(LOG_FICHEIRO, "a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except Exception:
            pass

    def limpar_historico_log(self):
        self.historico_log = []

    def _construir_sidebar(self):
        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(210)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(12, 18, 12, 18)
        layout.setSpacing(3)

        marca = QLabel("IPTV manager" if QTA_DISPONIVEL else "📺  IPTV manager")
        marca.setObjectName("MarcaApp")
        layout.addWidget(marca)

        separador = QFrame()
        separador.setObjectName("SeparadorSidebar")
        layout.addWidget(separador)
        layout.addSpacing(6)

        self.grupo_nav = QButtonGroup(self)
        self.grupo_nav.setExclusive(True)
        self.botoes_nav = []
        for texto, nome_pagina, nome_icone in ITENS_MENU:
            botao = QPushButton(f"  {texto}")
            botao.setObjectName("NavButton")
            botao.setCheckable(True)
            botao.setCursor(Qt.PointingHandCursor)
            ic = icone(nome_icone, COR_TEXTO_SECUNDARIO)
            if ic:
                botao.setIcon(ic)
            botao.clicked.connect(lambda checked, n=nome_pagina: self._navegar_para(n))
            self.grupo_nav.addButton(botao)
            self.botoes_nav.append(botao)
            layout.addWidget(botao)

        layout.addStretch()

        # ---- Painel de métricas no canto inferior esquerdo ----
        # (antes estavam por baixo do player; agora vivem aqui, sempre
        # visíveis independentemente da página onde estás)
        sep_metricas = QFrame()
        sep_metricas.setObjectName("SeparadorSidebar")
        layout.addWidget(sep_metricas)

        self.metrica_ativos = self._criar_metrica_sidebar(layout, "Canais ativos", "—")
        self.metrica_favoritos = self._criar_metrica_sidebar(layout, "Favoritos", "—")
        self.metrica_atualizacao = self._criar_metrica_sidebar(layout, "Última atualização", "—")
        return sidebar

    def _criar_metrica_sidebar(self, layout, rotulo, valor):
        bloco = QWidget()
        v = QVBoxLayout(bloco)
        v.setContentsMargins(8, 4, 8, 4)
        v.setSpacing(0)
        lbl_rotulo = QLabel(rotulo)
        lbl_rotulo.setStyleSheet(f"color: {COR_TEXTO_FRACO}; font-size: 8pt;")
        lbl_valor = QLabel(valor)
        lbl_valor.setStyleSheet(f"color: {COR_TEXTO}; font-size: 12pt; font-weight: 600;")
        v.addWidget(lbl_rotulo)
        v.addWidget(lbl_valor)
        layout.addWidget(bloco)
        return lbl_valor

    def _atualizar_metricas_sidebar(self, ativos, favoritos, total, texto_atualizacao):
        self.metrica_ativos.setText(f"{ativos}  ({total} no total)")
        self.metrica_favoritos.setText(str(favoritos))
        self.metrica_atualizacao.setText(texto_atualizacao)

    def mostrar_selecao_listas_arranque(self):
        """Mostra o diálogo de escolha de listas (só se houver listas) e
        define listas_sessao. Cancelar, ou escolher todas, equivale a "sem
        filtro" (carrega tudo) -- igual à versão Tkinter. Depois recarrega a
        página Por Género para refletir a escolha."""
        listas = self.core.ver_listas()
        if not listas:
            # sem listas configuradas -- não há nada a escolher; carrega na
            # mesma (página fica vazia, mas inicializada e consistente)
            self.listas_sessao = None
            self.paginas["por_genero"].definir_filtro_sessao(None)
            return
        dialogo = DialogoSelecaoListas(listas, self)
        if dialogo.exec() == QDialog.Accepted:
            indices = dialogo.indices()
            total = len(listas)
            if not indices:
                QMessageBox.information(
                    self, "Nada selecionado", "Não escolheste nenhuma lista — a carregar tudo.")
                self.listas_sessao = None
            elif len(indices) == total:
                self.listas_sessao = None
            else:
                self.listas_sessao = set(indices)
        else:
            self.listas_sessao = None
        self.paginas["por_genero"].definir_filtro_sessao(self.listas_sessao)

    def _navegar_para(self, nome_pagina):
        self.paginas["por_genero"].parar_preview_embutido()
        pagina = self.paginas[nome_pagina]
        # páginas que mostram dados do disco refrescam ao abrir (podem ter
        # mudado por causa de uma tarefa ou edição noutra página)
        if hasattr(pagina, "ao_abrir"):
            pagina.ao_abrir()
        self.pilha.setCurrentWidget(pagina)

    def closeEvent(self, event):
        """Antes de fechar, garante que nenhuma QThread fica "pendurada" --
        sem isto, fechar a app enquanto uma tarefa (Testes) ou o
        carregamento de canais ainda estava em curso dava o aviso "QThread:
        Destroyed while thread is still running" no terminal. Tenta parar
        com educação primeiro (espera um pouco); se não despachar a tempo,
        força."""
        pg = self.paginas["por_genero"]
        pg.parar_preview_embutido()
        if hasattr(pg, "_timer_logos"):
            pg._timer_logos.stop()
        self._finalizar_thread(getattr(pg, "_worker_carregamento", None))
        self._finalizar_thread(self._tarefa)
        super().closeEvent(event)

    @staticmethod
    def _finalizar_thread(thread, espera_ms=1500):
        if thread is None:
            return
        try:
            if thread.isRunning():
                thread.quit()
                if not thread.wait(espera_ms):
                    thread.terminate()
                    thread.wait()
        except RuntimeError:
            pass  # o objeto Qt já tinha sido destruído entretanto -- nada a fazer


def main():
    app = QApplication(sys.argv)
    app.setStyleSheet(folha_de_estilo())
    janela = JanelaPrincipal()
    janela.show()
    # QTimer.singleShot(0, ...) em vez de chamar já: deixa o ciclo de eventos
    # do Qt arrancar e pintar a janela primeiro -- sem isto, o diálogo modal
    # começava o SEU próprio ciclo de eventos antes da janela principal
    # alguma vez chegar a ser desenhada no ecrã, dando a sensação de que a
    # app "carrega tudo" antes de aparecer alguma coisa.
    QTimer.singleShot(0, janela.mostrar_selecao_listas_arranque)
    # Regenerar a M3U no arranque (em segundo plano, depois do diálogo) --
    # garante que o TiviMate recebe sempre a versão atualizada na próxima
    # vez que fizer refresh, mesmo que a app tenha estado fechada vários dias.
    QTimer.singleShot(100, janela._regenerar_m3u_auto)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
