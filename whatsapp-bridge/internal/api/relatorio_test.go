package api

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func pedido(chave, corpo string) *http.Request {
	r := httptest.NewRequest(http.MethodPost, "/api/relatorio", strings.NewReader(corpo))
	if chave != "" {
		r.Header.Set("X-API-Key", chave)
	}
	return r
}

func TestRelatorioDesligadoSemChave(t *testing.T) {
	t.Setenv("API_KEY_RELATORIOS", "")
	t.Setenv("DESTINOS_RELATORIOS", "1@s.whatsapp.net")
	if _, st, _ := validarRelatorio(pedido("x", `{"recipient":"1@s.whatsapp.net","message":"oi"}`)); st != http.StatusNotFound {
		t.Fatalf("sem API_KEY_RELATORIOS a rota deveria estar desligada, veio %d", st)
	}
}

func TestRelatorioRegras(t *testing.T) {
	t.Setenv("API_KEY_RELATORIOS", "chave-relatorios")
	t.Setenv("API_KEY", "chave-geral")
	t.Setenv("DESTINOS_RELATORIOS", " 1@s.whatsapp.net , 123-456@g.us ")
	casos := []struct {
		nome, chave, corpo string
		status             int
	}{
		{"ok no proprio chat", "chave-relatorios", `{"recipient":"1@s.whatsapp.net","message":"*Inadimplência*"}`, 0},
		{"ok no grupo", "chave-relatorios", `{"recipient":"123-456@g.us","message":"oi"}`, 0},
		{"chave geral nao vale aqui", "chave-geral", `{"recipient":"1@s.whatsapp.net","message":"oi"}`, http.StatusUnauthorized},
		{"sem chave", "", `{"recipient":"1@s.whatsapp.net","message":"oi"}`, http.StatusUnauthorized},
		{"destino fora da lista", "chave-relatorios", `{"recipient":"2@s.whatsapp.net","message":"oi"}`, http.StatusForbidden},
		{"texto vazio", "chave-relatorios", `{"recipient":"1@s.whatsapp.net","message":"  "}`, http.StatusBadRequest},
		{"texto grande", "chave-relatorios", `{"recipient":"1@s.whatsapp.net","message":"` + strings.Repeat("a", maxTextoRelatorio+1) + `"}`, http.StatusBadRequest},
		{"json invalido", "chave-relatorios", `{`, http.StatusBadRequest},
	}
	for _, c := range casos {
		if _, st, motivo := validarRelatorio(pedido(c.chave, c.corpo)); st != c.status {
			t.Errorf("%s: status %d (%s), esperado %d", c.nome, st, motivo, c.status)
		}
	}
	r := httptest.NewRequest(http.MethodGet, "/api/relatorio", nil)
	r.Header.Set("X-API-Key", "chave-relatorios")
	if _, st, _ := validarRelatorio(r); st != http.StatusMethodNotAllowed {
		t.Errorf("GET deveria ser recusado, veio %d", st)
	}
}
