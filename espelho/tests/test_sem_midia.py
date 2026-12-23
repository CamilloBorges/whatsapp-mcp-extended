"""Testes da lista de chats sem download automático. Precisam de ESPELHO_TEST_DB_URL."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402

from principal import aplicar_migracoes  # noqa: E402
from sem_midia import ARQUIVO, gravar_sem_midia  # noqa: E402

URL = os.environ.get("ESPELHO_TEST_DB_URL")
pytestmark = pytest.mark.skipif(not URL, reason="defina ESPELHO_TEST_DB_URL (Postgres descartável)")


@pytest.fixture
def pg():
    with psycopg.connect(URL, autocommit=True) as con:
        con.execute("DROP SCHEMA IF EXISTS conta_teste CASCADE")
        aplicar_migracoes(con, "teste")
        for classe in ("trabalho", "pessoal", "treinamento", "a_classificar", "ruido", "ignorar"):
            con.execute("INSERT INTO chats (jid, tipo, classificacao) VALUES (%s, 'grupo', %s)", (f"{classe}@g.us", classe))
        yield con


def test_lista_so_ruido_e_ignorar(pg, tmp_path):
    assert gravar_sem_midia(pg, tmp_path) is True
    assert (tmp_path / ARQUIVO).read_bytes() == b"ignorar@g.us\nruido@g.us\n"
    assert [p.name for p in tmp_path.iterdir()] == [ARQUIVO]  # sem o temporário


def test_so_regrava_quando_muda(pg, tmp_path):
    gravar_sem_midia(pg, tmp_path)
    assert gravar_sem_midia(pg, tmp_path) is False
    pg.execute("UPDATE chats SET classificacao = 'trabalho' WHERE jid = 'ruido@g.us'")
    assert gravar_sem_midia(pg, tmp_path) is True
    assert (tmp_path / ARQUIVO).read_bytes() == b"ignorar@g.us\n"


def test_ninguem_na_lista_esvazia_o_arquivo(pg, tmp_path):
    gravar_sem_midia(pg, tmp_path)
    pg.execute("UPDATE chats SET classificacao = 'trabalho'")
    assert gravar_sem_midia(pg, tmp_path) is True
    assert (tmp_path / ARQUIVO).read_bytes() == b""
