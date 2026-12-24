package api

import (
	"database/sql"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"
	"time"

	_ "github.com/mattn/go-sqlite3"
)

func pedidoLeitura(metodo, chave, url string) *http.Request {
	r := httptest.NewRequest(metodo, url, nil)
	if chave != "" {
		r.Header.Set("X-API-Key", chave)
	}
	return r
}

func TestLeituraDesligadaSemChave(t *testing.T) {
	t.Setenv("API_KEY_LEITURA", "")
	t.Setenv("CHATS_LEITURA", "1@g.us")
	if _, st, _ := validarLeitura(pedidoLeitura(http.MethodGet, "x", "/api/leitura?chat_jid=1@g.us")); st != http.StatusNotFound {
		t.Fatalf("sem API_KEY_LEITURA a rota deveria estar desligada, veio %d", st)
	}
}

func TestValidarLeitura(t *testing.T) {
	t.Setenv("API_KEY_LEITURA", "chave-leitura")
	t.Setenv("CHATS_LEITURA", " 1@g.us , 2@g.us ")
	casos := []struct {
		nome, metodo, chave, url string
		quer                     int
	}{
		{"ok", http.MethodGet, "chave-leitura", "/api/leitura?chat_jid=1@g.us", 0},
		{"ok segundo chat", http.MethodGet, "chave-leitura", "/api/leitura?chat_jid=2@g.us", 0},
		{"sem chave", http.MethodGet, "", "/api/leitura?chat_jid=1@g.us", http.StatusUnauthorized},
		{"chave errada", http.MethodGet, "outra", "/api/leitura?chat_jid=1@g.us", http.StatusUnauthorized},
		{"chave geral nao serve", http.MethodGet, "chave-geral", "/api/leitura?chat_jid=1@g.us", http.StatusUnauthorized},
		{"chat fora da lista", http.MethodGet, "chave-leitura", "/api/leitura?chat_jid=3@s.whatsapp.net", http.StatusForbidden},
		{"sem chat", http.MethodGet, "chave-leitura", "/api/leitura", http.StatusForbidden},
		{"metodo", http.MethodPost, "chave-leitura", "/api/leitura?chat_jid=1@g.us", http.StatusMethodNotAllowed},
	}
	for _, c := range casos {
		t.Run(c.nome, func(t *testing.T) {
			_, st, _ := validarLeitura(pedidoLeitura(c.metodo, c.chave, c.url))
			if st != c.quer {
				t.Fatalf("queria %d, veio %d", c.quer, st)
			}
		})
	}
}

func bancoLeitura(t *testing.T) *sql.DB {
	t.Helper()
	db, err := sql.Open("sqlite3", filepath.Join(t.TempDir(), "m.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { db.Close() })
	if _, err := db.Exec(`CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, sender_name TEXT,
		content TEXT, timestamp TIMESTAMP, is_from_me BOOLEAN, media_type TEXT, filename TEXT,
		quoted_message_id TEXT)`); err != nil {
		t.Fatal(err)
	}
	return db
}

func TestLerMensagensCortaPorDataEFuso(t *testing.T) {
	db := bancoLeitura(t)
	sp := time.FixedZone("BRT", -3*3600)
	ins := func(id, chat string, quando time.Time) {
		if _, err := db.Exec(`INSERT INTO messages VALUES (?, ?, 's', 'Caixa', 'oi', ?, 0, '', '', '')`, id, chat, quando); err != nil {
			t.Fatal(err)
		}
	}
	ins("antiga", "1@g.us", time.Date(2026, 12, 22, 20, 0, 0, 0, sp)) // 23:00 UTC do dia 22
	ins("nova2", "1@g.us", time.Date(2026, 12, 23, 10, 0, 0, 0, sp))
	ins("nova1", "1@g.us", time.Date(2026, 12, 22, 22, 30, 0, 0, sp)) // 01:30 UTC do dia 23
	ins("outro", "2@g.us", time.Date(2026, 12, 23, 10, 0, 0, 0, sp))

	desde := time.Date(2026, 12, 23, 0, 0, 0, 0, time.UTC)
	msgs, err := lerMensagens(db, "1@g.us", desde, 10)
	if err != nil {
		t.Fatal(err)
	}
	if len(msgs) != 2 || msgs[0].ID != "nova1" || msgs[1].ID != "nova2" {
		t.Fatalf("queria [nova1 nova2] em ordem, veio %+v", msgs)
	}
	if msgs, _ := lerMensagens(db, "1@g.us", desde, 1); len(msgs) != 1 || msgs[0].ID != "nova1" {
		t.Fatalf("limite 1 deveria trazer só a mais antiga desde o corte, veio %+v", msgs)
	}
	if msgs, _ := lerMensagens(db, "3@g.us", desde, 10); msgs == nil || len(msgs) != 0 {
		t.Fatalf("chat sem mensagens deveria vir lista vazia, veio %#v", msgs)
	}
}

func TestCaminhosMidia(t *testing.T) {
	store := t.TempDir()
	c := caminhosMidia(store, "120363@g.us", "ABC:1", "image", "")
	if len(c) != 2 {
		t.Fatalf("queria 2 caminhos, veio %v", c)
	}
	if c[0] != filepath.Join(store, "120363_g.us", "ABC_1.bin") {
		t.Fatalf("caminho do download automático errado: %s", c[0])
	}
	if c[1] != filepath.Join(store, "media", sanitizePath("120363@g.us"), sanitizePath("ABC:1")+".jpg") {
		t.Fatalf("caminho do download da API errado: %s", c[1])
	}
	if d := caminhosMidia(store, "1@g.us", "X", "document", "comprovante.pdf"); filepath.Ext(d[1]) != ".pdf" {
		t.Fatalf("documento deveria manter a extensão do arquivo: %s", d[1])
	}
}
