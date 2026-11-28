#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
YouTube Channel Downloader — Windows 10
- Múltiplos canais (um por linha)
- Um arquivo de estado por canal em %USERPROFILE%\\.youtube_downloader\\
- Subpasta por canal dentro da pasta destino
- Data de publicação (yyyy-mm-dd) no início do nome do arquivo
- Cores na lista: cinza (pendente), amarelo (baixando), verde (ok), vermelho (erro)
- Botões "Encerrar sessão" e "Continuar sessão"
- Caixa inferior-esquerda: nome do canal, nº de vídeos e estimativa em GB
"""

import sys
import os
import re
import json
import threading
from pathlib import Path
from datetime import datetime, timezone

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLineEdit, QLabel, QTextEdit, QFileDialog,
    QComboBox, QProgressBar, QMessageBox, QSplitter, QPlainTextEdit
)
from PyQt5.QtCore import Qt, pyqtSignal, QObject
from PyQt5.QtGui import QFont, QColor, QTextCharFormat

import yt_dlp


# ---------------------------------------------------------------------------
# Pastas de estado persistentes — Windows: %USERPROFILE%\.youtube_downloader
# ---------------------------------------------------------------------------
BASE_ESTADO = Path(os.environ.get("USERPROFILE", Path.home())) / ".youtube_downloader"
BASE_ESTADO.mkdir(parents=True, exist_ok=True)

INDEX_ARQUIVO = BASE_ESTADO / "index.json"
CONFIG_ARQUIVO = BASE_ESTADO / "config.json"


def sanitizar_nome(nome: str, maxlen: int = 100) -> str:
    """Remove caracteres inválidos para nome de pasta/arquivo no Windows."""
    nome = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", nome)
    nome = re.sub(r"\s+", " ", nome).strip(" .")
    return nome[:maxlen] or "canal"


def slug_canal(url: str) -> str:
    u = url.rstrip("/")
    m = re.search(r"/(@[^/]+)", u)
    if m:
        return sanitizar_nome(m.group(1).lstrip("@"))
    m = re.search(r"/channel/([^/]+)", u)
    if m:
        return sanitizar_nome(m.group(1))
    m = re.search(r"/c/([^/]+)", u)
    if m:
        return sanitizar_nome(m.group(1))
    m = re.search(r"/user/([^/]+)", u)
    if m:
        return sanitizar_nome(m.group(1))
    return sanitizar_nome(u.split("//")[-1].split("?")[0])


def carregar_index() -> dict:
    if INDEX_ARQUIVO.exists():
        try:
            return json.loads(INDEX_ARQUIVO.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def salvar_index(idx: dict):
    INDEX_ARQUIVO.write_text(
        json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def estado_path(slug: str) -> Path:
    return BASE_ESTADO / f"estado_{slug}.json"


def carregar_estado(slug: str) -> dict:
    p = estado_path(slug)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def salvar_estado(slug: str, estado: dict):
    estado_path(slug).write_text(
        json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# Sinais thread → GUI
# ---------------------------------------------------------------------------
class Sinais(QObject):
    log = pyqtSignal(str)
    progresso = pyqtSignal(int, str)
    video_atual = pyqtSignal(str)
    status_pasta = pyqtSignal(str)
    contador = pyqtSignal(int, int)
    barra_geral = pyqtSignal(int)
    lista_atualizada = pyqtSignal()
    resumo_atualizado = pyqtSignal(str)
    finalizado = pyqtSignal()


# ---------------------------------------------------------------------------
# Janela principal
# ---------------------------------------------------------------------------
class YouTubeDownloader(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("YouTube Channel Downloader (Windows 10)")
        self.resize(1200, 800)

        self.sinais = Sinais()
        self.thread_atual = None
        self.parar = False
        self.em_execucao = False

        # { slug: {"url":..., "nome":..., "pasta":..., "videos":[...] } }
        self.canais = {}
        self.index = carregar_index()

        # 1) Cria widgets PRIMEIRO
        self._construir_ui()

        # 2) Conecta sinais DEPOIS que os widgets existem
        self.sinais.log.connect(self._append_log)
        self.sinais.progresso.connect(self._atualizar_progresso)
        self.sinais.video_atual.connect(self._atualizar_video_atual)
        self.sinais.status_pasta.connect(self._atualizar_pasta)
        self.sinais.contador.connect(self._atualizar_contador)
        self.sinais.barra_geral.connect(self.barra_geral.setValue)
        self.sinais.lista_atualizada.connect(self._atualizar_lista)
        self.sinais.resumo_atualizado.connect(self._atualizar_resumo)
        self.sinais.finalizado.connect(self._finalizar)

        # 3) Restaura configuração persistida
        self._restaurar_config()

    # ------------------------------------------------------------------ UI
    def _construir_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        # --- Canais (multi-linha) ---------------------------------------
        topo = QHBoxLayout()

        col_esq = QVBoxLayout()
        col_esq.addWidget(QLabel("Links dos canais (um por linha):"))
        self.entrada_canais = QPlainTextEdit()
        self.entrada_canais.setPlaceholderText(
            "https://www.youtube.com/@canal1\nhttps://www.youtube.com/@canal2\n..."
        )
        self.entrada_canais.setFixedHeight(110)
        col_esq.addWidget(self.entrada_canais)
        topo.addLayout(col_esq, 3)

        col_dir = QVBoxLayout()
        col_dir.addWidget(QLabel("Pasta destino (será criada subpasta por canal):"))
        linha_p = QHBoxLayout()
        self.entrada_pasta = QLineEdit()
        self.entrada_pasta.setPlaceholderText("Ex.: C:\\Users\\Você\\Videos\\YouTube")
        linha_p.addWidget(self.entrada_pasta, 1)
        btn_pasta = QPushButton("Procurar...")
        btn_pasta.clicked.connect(self._escolher_pasta)
        linha_p.addWidget(btn_pasta)
        col_dir.addLayout(linha_p)

        linha_fmt = QHBoxLayout()
        linha_fmt.addWidget(QLabel("Formato:"))
        self.combo_formato = QComboBox()
        self.combo_formato.addItems(["mp4", "mkv", "webm", "mp3 (áudio)"])
        linha_fmt.addWidget(self.combo_formato)
        linha_fmt.addWidget(QLabel("Resolução:"))
        self.combo_resolucao = QComboBox()
        self.combo_resolucao.addItems(
            ["Melhor disponível", "2160p", "1440p", "1080p", "720p", "480p", "360p"]
        )
        linha_fmt.addWidget(self.combo_resolucao)
        linha_fmt.addStretch(1)
        col_dir.addLayout(linha_fmt)

        topo.addLayout(col_dir, 2)
        layout.addLayout(topo)

        # --- Barra de botões --------------------------------------------
        linha_btn = QHBoxLayout()
        self.btn_escanear = QPushButton("🔍 Escanear canais")
        self.btn_escanear.setStyleSheet("font-weight:bold; padding:6px 12px;")
        self.btn_escanear.clicked.connect(self.escanear)
        linha_btn.addWidget(self.btn_escanear)

        self.btn_baixar = QPushButton("⬇ Baixar lista")
        self.btn_baixar.clicked.connect(self.baixar)
        linha_btn.addWidget(self.btn_baixar)

        self.btn_continuar = QPushButton("▶ Continuar sessão")
        self.btn_continuar.clicked.connect(self.continuar_sessao)
        linha_btn.addWidget(self.btn_continuar)

        self.btn_encerrar = QPushButton("⏹ Encerrar sessão")
        self.btn_encerrar.clicked.connect(self.encerrar_sessao)
        self.btn_encerrar.setEnabled(False)
        linha_btn.addWidget(self.btn_encerrar)

        linha_btn.addStretch(1)
        layout.addLayout(linha_btn)

        # --- Splitter principal -----------------------------------------
        splitter = QSplitter(Qt.Horizontal)
        layout.addWidget(splitter, 1)

        # Painel esquerdo: lista de vídeos + resumo
        painel_esq = QWidget()
        v_esq = QVBoxLayout(painel_esq)
        v_esq.setContentsMargins(0, 0, 0, 0)
        v_esq.addWidget(QLabel("📋 Vídeos encontrados (cores = status):"))
        self.lista_videos = QTextEdit()
        self.lista_videos.setReadOnly(True)
        self.lista_videos.setFont(QFont("Consolas", 9))
        v_esq.addWidget(self.lista_videos, 1)

        v_esq.addWidget(QLabel("📊 Resumo dos canais:"))
        self.caixa_resumo = QPlainTextEdit()
        self.caixa_resumo.setReadOnly(True)
        self.caixa_resumo.setFont(QFont("Consolas", 9))
        self.caixa_resumo.setFixedHeight(130)
        v_esq.addWidget(self.caixa_resumo)

        splitter.addWidget(painel_esq)

        # Painel direito: progresso
        painel_dir = QWidget()
        v_dir = QVBoxLayout(painel_dir)
        v_dir.setContentsMargins(0, 0, 0, 0)

        v_dir.addWidget(QLabel("📁 Pasta destino:"))
        self.lbl_pasta = QLabel("—")
        self.lbl_pasta.setWordWrap(True)
        self.lbl_pasta.setStyleSheet(
            "background:#f0f0f0; padding:6px; border:1px solid #ccc;"
        )
        v_dir.addWidget(self.lbl_pasta)

        v_dir.addWidget(QLabel("▶ Vídeo atual:"))
        self.lbl_video_atual = QLabel("—")
        self.lbl_video_atual.setWordWrap(True)
        v_dir.addWidget(self.lbl_video_atual)

        v_dir.addWidget(QLabel("Progresso do vídeo:"))
        self.barra_video = QProgressBar()
        v_dir.addWidget(self.barra_video)

        v_dir.addWidget(QLabel("Progresso geral (canal):"))
        self.barra_geral = QProgressBar()
        v_dir.addWidget(self.barra_geral)

        self.lbl_contador = QLabel("0 / 0 vídeos")
        self.lbl_contador.setAlignment(Qt.AlignCenter)
        v_dir.addWidget(self.lbl_contador)

        v_dir.addWidget(QLabel("📝 Log:"))
        self.caixa_log = QTextEdit()
        self.caixa_log.setReadOnly(True)
        self.caixa_log.setFont(QFont("Consolas", 8))
        v_dir.addWidget(self.caixa_log, 1)

        splitter.addWidget(painel_dir)
        splitter.setSizes([650, 550])

    # --------------------------------------------------------- config persist
    def _restaurar_config(self):
        if not CONFIG_ARQUIVO.exists():
            return
        try:
            cfg = json.loads(CONFIG_ARQUIVO.read_text(encoding="utf-8"))
        except Exception:
            return
        self.entrada_canais.setPlainText(cfg.get("canais", ""))
        self.entrada_pasta.setText(cfg.get("pasta", ""))
        if cfg.get("pasta"):
            self.lbl_pasta.setText(cfg["pasta"])
        if cfg.get("formato"):
            self.combo_formato.setCurrentText(cfg["formato"])
        if cfg.get("resolucao"):
            self.combo_resolucao.setCurrentText(cfg["resolucao"])

    def _salvar_config(self):
        cfg = {
            "canais": self.entrada_canais.toPlainText().strip(),
            "pasta": self.entrada_pasta.text().strip(),
            "formato": self.combo_formato.currentText(),
            "resolucao": self.combo_resolucao.currentText(),
        }
        try:
            CONFIG_ARQUIVO.write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as e:
            print("Erro ao salvar config:", e)

    # -------------------------------------------------------------- callbacks
    def _escolher_pasta(self):
        p = QFileDialog.getExistingDirectory(self, "Escolha a pasta destino")
        if p:
            self.entrada_pasta.setText(p)
            self.lbl_pasta.setText(p)

    def _append_log(self, t):
        self.caixa_log.append(t)

    def _atualizar_progresso(self, pct, texto):
        self.barra_video.setValue(int(pct))
        if texto:
            self.barra_video.setFormat(f"{texto} — %p%")

    def _atualizar_video_atual(self, t):
        self.lbl_video_atual.setText(t)

    def _atualizar_pasta(self, p):
        self.lbl_pasta.setText(p)

    def _atualizar_contador(self, atual, total):
        self.lbl_contador.setText(f"{atual} / {total} vídeos")

    def _atualizar_resumo(self, texto):
        self.caixa_resumo.setPlainText(texto)

    # ---------------------------------------------------------- lista colorida
    def _atualizar_lista(self):
        self.lista_videos.clear()
        cursor = self.lista_videos.textCursor()

        cores = {
            "pendente":  QColor("#e6e6e6"),
            "baixando":  QColor("#fff3b0"),
            "concluido": QColor("#c8f0c8"),
            "erro":      QColor("#f7c1c1"),
        }
        marcas = {
            "pendente": "⏳", "baixando": "⬇",
            "concluido": "✅", "erro": "❌",
        }

        for slug, dados in self.canais.items():
            fmt_h = QTextCharFormat()
            fmt_h.setFontWeight(QFont.Bold)
            cursor.insertText(f"\n=== {dados['nome']} ===\n", fmt_h)

            for v in dados.get("videos", []):
                status = v.get("status", "pendente")
                fmt = QTextCharFormat()
                fmt.setBackground(cores.get(status, QColor("#ffffff")))
                linha = f"{marcas.get(status,'•')}  {v['data']}  {v['titulo']}\n"
                cursor.insertText(linha, fmt)

        self.lista_videos.setTextCursor(cursor)

    # ------------------------------------------------------------- finalizar
    def _finalizar(self):
        self.em_execucao = False
        self.btn_escanear.setEnabled(True)
        self.btn_baixar.setEnabled(True)
        self.btn_continuar.setEnabled(True)
        self.btn_encerrar.setEnabled(False)
        self.barra_video.setValue(0)
        self._atualizar_lista()
        self._atualizar_resumo(self._montar_resumo())

    # ------------------------------------------------------------- helpers
    def _montar_resumo(self) -> str:
        linhas = []
        for slug, d in self.canais.items():
            n = len(d.get("videos", []))
            total_bytes = sum(v.get("tamanho_bytes", 0) or 0 for v in d["videos"])
            gb = total_bytes / (1024 ** 3)
            concluidos = sum(1 for v in d["videos"] if v.get("status") == "concluido")
            linhas.append(
                f"{d['nome']:<30} | vídeos: {n:>4} | concluídos: {concluidos:>4} "
                f"| estimativa: {gb:6.2f} GB"
            )
        if not linhas:
            return "(nenhum canal escaneado)"
        return "\n".join(linhas)

    def _ler_urls(self):
        urls = [l.strip() for l in self.entrada_canais.toPlainText().splitlines()]
        return [u for u in urls if u.startswith("http")]

    def _salvar_estado_canal(self, slug: str):
        d = self.canais[slug]
        try:
            salvar_estado(slug, {
                "url": d["url"],
                "nome": d["nome"],
                "pasta": d["pasta"],
                "videos": d["videos"],
            })
        except Exception as e:
            self.sinais.log.emit(f"⚠ Falha ao salvar estado '{slug}': {e}")

    # ================================================================ SCAN
    def escanear(self):
        if self.em_execucao:
            QMessageBox.information(self, "Info", "Já existe uma operação em andamento.")
            return
        urls = self._ler_urls()
        pasta = self.entrada_pasta.text().strip()
        if not urls:
            QMessageBox.warning(self, "Atenção", "Informe pelo menos um link de canal.")
            return
        if not pasta or not os.path.isdir(pasta):
            QMessageBox.warning(self, "Atenção", "Escolha uma pasta destino válida.")
            return

        self._salvar_config()
        self.caixa_log.clear()
        self.em_execucao = True
        self.parar = False
        self.btn_escanear.setEnabled(False)
        self.btn_baixar.setEnabled(False)
        self.btn_continuar.setEnabled(False)
        self.btn_encerrar.setEnabled(True)

        self.thread_atual = threading.Thread(
            target=self._worker_escanear, args=(urls,), daemon=True
        )
        self.thread_atual.start()

    def _worker_escanear(self, urls):
        try:
            self.canais = {}
            self.index = carregar_index()
            for url in urls:
                if self.parar:
                    break
                slug = slug_canal(url)
                pasta_canal = Path(self.entrada_pasta.text().strip()) / slug
                try:
                    pasta_canal.mkdir(parents=True, exist_ok=True)
                except Exception as e:
                    self.sinais.log.emit(f"❌ Não foi possível criar pasta '{pasta_canal}': {e}")
                    continue

                self.sinais.log.emit(f"🔍 Escaneando {url} ...")

                try:
                    videos = self._extrair_videos(url)
                except Exception as e:
                    self.sinais.log.emit(f"❌ Falha ao escanear '{url}': {e}")
                    continue

                anterior = carregar_estado(slug).get("videos", [])
                anteriores_por_id = {v["id"]: v for v in anterior}

                for v in videos:
                    old = anteriores_por_id.get(v["id"])
                    if old and old.get("status") == "concluido":
                        v["status"] = "concluido"
                        v["tamanho_bytes"] = old.get("tamanho_bytes", 0)
                    else:
                        v["status"] = "pendente"
                        v.setdefault("tamanho_bytes", 0)

                nome_canal = self._nome_canal(url)
                self.canais[slug] = {
                    "url": url,
                    "nome": nome_canal,
                    "pasta": str(pasta_canal),
                    "videos": videos,
                }
                self.index[slug] = {
                    "url": url,
                    "nome": nome_canal,
                    "pasta": str(pasta_canal),
                }
                self._salvar_estado_canal(slug)

                self.sinais.log.emit(f"✅ {nome_canal}: {len(videos)} vídeo(s).")
                self.sinais.lista_atualizada.emit()
                self.sinais.resumo_atualizado.emit(self._montar_resumo())

            salvar_index(self.index)
            self.sinais.log.emit("🏁 Escaneamento concluído.")
        except Exception as e:
            self.sinais.log.emit(f"❌ Erro no escaneamento: {e}")
        finally:
            self.sinais.finalizado.emit()

    def _nome_canal(self, url: str) -> str:
        try:
            opts = {"quiet": True, "skip_download": True, "extract_flat": True}
            u = url.rstrip("/")
            if not any(s in u for s in ("/videos", "/streams", "/shorts")):
                u += "/videos"
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(u, download=False)
                nome = info.get("uploader") or info.get("channel") or info.get("title")
                if nome:
                    return sanitizar_nome(nome)
        except Exception:
            pass
        return slug_canal(url)

    def _extrair_videos(self, url: str) -> list:
        opts = {
            "quiet": True,
            "extract_flat": "in_playlist",
            "skip_download": True,
            "ignoreerrors": True,
        }
        u = url.rstrip("/")
        if not any(s in u for s in ("/videos", "/streams", "/shorts")):
            u += "/videos"

        videos = []
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(u, download=False)
            for e in info.get("entries", []) or []:
                if not e:
                    continue
                vid = e.get("id")
                if not vid:
                    continue
                ts = e.get("timestamp") or e.get("release_timestamp")
                if ts:
                    data = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                else:
                    data = "0000-00-00"
                videos.append({
                    "id": vid,
                    "titulo": e.get("title") or vid,
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "data": data,
                    "status": "pendente",
                    "tamanho_bytes": 0,
                })
        return videos

    # =============================================================== DOWNLOAD
    def baixar(self):
        if self.em_execucao:
            QMessageBox.information(self, "Info", "Já existe uma operação em andamento.")
            return
        if not self.canais:
            QMessageBox.information(self, "Info", "Escaneie primeiro os canais.")
            return
        self._iniciar_download()

    def continuar_sessao(self):
        if self.em_execucao:
            QMessageBox.information(self, "Info", "Já existe uma operação em andamento.")
            return
        if not self.canais:
            self._recarregar_do_index()
        if not self.canais:
            QMessageBox.information(
                self, "Info",
                "Nenhuma sessão anterior encontrada. Escaneie os canais primeiro."
            )
            return
        pendentes = sum(
            1 for d in self.canais.values()
            for v in d["videos"] if v["status"] in ("pendente", "baixando", "erro")
        )
        if pendentes == 0:
            QMessageBox.information(self, "Info", "Nada pendente para baixar.")
            return
        self._iniciar_download()

    def _recarregar_do_index(self):
        idx = carregar_index()
        if not idx:
            return
        self.canais = {}
        for slug, meta in idx.items():
            est = carregar_estado(slug)
            if est and est.get("videos") is not None:
                self.canais[slug] = {
                    "url": est.get("url", meta.get("url")),
                    "nome": est.get("nome", meta.get("nome", slug)),
                    "pasta": est.get("pasta", meta.get("pasta")),
                    "videos": est["videos"],
                }
        self._atualizar_lista()
        self._atualizar_resumo(self._montar_resumo())

    def _iniciar_download(self):
        self.em_execucao = True
        self.parar = False
        self.btn_escanear.setEnabled(False)
        self.btn_baixar.setEnabled(False)
        self.btn_continuar.setEnabled(False)
        self.btn_encerrar.setEnabled(True)
        self.thread_atual = threading.Thread(target=self._worker_baixar, daemon=True)
        self.thread_atual.start()

    def encerrar_sessao(self):
        if not self.em_execucao:
            return
        self.parar = True
        self.sinais.log.emit(
            "⏸ Encerramento solicitado — terminando o vídeo atual antes de parar..."
        )

    # ------------------------------ worker de download
    def _worker_baixar(self):
        try:
            for slug, dados in self.canais.items():
                if self.parar:
                    break
                videos = dados["videos"]
                total = len(videos)
                try:
                    Path(dados["pasta"]).mkdir(parents=True, exist_ok=True)
                except Exception as e:
                    self.sinais.log.emit(
                        f"❌ Não foi possível criar pasta '{dados['pasta']}': {e}"
                    )
                    continue

                for i, v in enumerate(videos):
                    if self.parar:
                        break
                    if v["status"] == "concluido":
                        continue

                    v["status"] = "baixando"
                    self._salvar_estado_canal(slug)
                    self.sinais.lista_atualizada.emit()
                    self.sinais.video_atual.emit(f"{dados['nome']} — {v['titulo']}")
                    self.sinais.contador.emit(i + 1, total)
                    self.sinais.barra_geral.emit(int(i * 100 / max(1, total)))
                    self.sinais.progresso.emit(0, "Iniciando")

                    try:
                        self._baixar_video(dados, v)
                        v["status"] = "concluido"
                    except Exception as e:
                        v["status"] = "erro"
                        self.sinais.log.emit(f"❌ '{v['titulo']}': {e}")

                    self._salvar_estado_canal(slug)
                    self.sinais.lista_atualizada.emit()
                    self.sinais.resumo_atualizado.emit(self._montar_resumo())

                if not self.parar:
                    self.sinais.barra_geral.emit(100)

            if self.parar:
                self.sinais.log.emit("⏹ Sessão encerrada pelo usuário.")
            else:
                self.sinais.log.emit("🏁 Todos os downloads concluídos.")
        except Exception as e:
            self.sinais.log.emit(f"❌ Erro no download: {e}")
        finally:
            self.sinais.finalizado.emit()

    def _baixar_video(self, dados_canal: dict, v: dict):
        formato = self.combo_formato.currentText()
        resolucao = self.combo_resolucao.currentText()
        pasta = dados_canal["pasta"]

        altura = None
        if resolucao != "Melhor disponível":
            altura = int(resolucao.replace("p", ""))

        data_prefix = v.get("data", "0000-00-00")
        if data_prefix.startswith("0000"):
            try:
                with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True}) as ydl:
                    info = ydl.extract_info(v["url"], download=False)
                    ud = info.get("upload_date")
                    if ud and len(ud) == 8:
                        data_prefix = f"{ud[:4]}-{ud[4:6]}-{ud[6:]}"
                        v["data"] = data_prefix
            except Exception:
                pass

        # nome final: yyyy-mm-dd - Título.ext
        outtmpl = os.path.join(pasta, f"{data_prefix} - %(title)s.%(ext)s")

        if formato.startswith("mp3"):
            ydl_fmt = "bestaudio/best"
            pos = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }]
        else:
            if altura:
                ydl_fmt = (
                    f"bestvideo[height<={altura}][ext={formato}]+bestaudio/"
                    f"bestvideo[height<={altura}]+bestaudio/"
                    f"best[height<={altura}]"
                )
            else:
                ydl_fmt = (
                    f"bestvideo[ext={formato}]+bestaudio/"
                    f"bestvideo+bestaudio/best"
                )
            pos = [{"key": "FFmpegVideoRemuxer", "preferedformat": formato}]

        def hook(d):
            if d["status"] == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                done = d.get("downloaded_bytes", 0)
                if total:
                    v["tamanho_bytes"] = max(v.get("tamanho_bytes", 0), total)
                    pct = int(done * 100 / total)
                    self.sinais.progresso.emit(
                        pct,
                        f"{d.get('_speed_str','').strip()} ETA {d.get('_eta_str','').strip()}"
                    )
                else:
                    self.sinais.progresso.emit(0, "Baixando...")
            elif d["status"] == "finished":
                self.sinais.progresso.emit(100, "Processando (ffmpeg)...")

        opts = {
            "format": ydl_fmt,
            "outtmpl": outtmpl,
            "merge_output_format": formato if not formato.startswith("mp3") else None,
            "postprocessors": pos,
            "quiet": True,
            "no_warnings": True,
            "ignoreerrors": False,
            "continuedl": True,
            "retries": 10,
            "fragment_retries": 10,
            "progress_hooks": [hook],
            "noprogress": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([v["url"]])


# ---------------------------------------------------------------------------
def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = YouTubeDownloader()
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()