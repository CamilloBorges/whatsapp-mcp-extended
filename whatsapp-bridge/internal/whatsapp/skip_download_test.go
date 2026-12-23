package whatsapp

import (
	"os"
	"path/filepath"
	"testing"
)

func TestSkipAutoDownload(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("STORE_DIR", dir)

	if skipAutoDownload("111@g.us") {
		t.Fatal("without the list, nothing should be skipped")
	}

	list := "111@g.us\n222@lid\n"
	if err := os.WriteFile(filepath.Join(dir, skipAutoDownloadFile), []byte(list), 0o600); err != nil {
		t.Fatal(err)
	}

	tests := map[string]bool{
		"111@g.us":  true,
		"222@lid":   true,
		"11@g.us":   false, // partial match
		"333@g.us":  false,
		"111@g.us2": false,
	}
	for jid, want := range tests {
		if got := skipAutoDownload(jid); got != want {
			t.Errorf("skipAutoDownload(%q) = %v, want %v", jid, got, want)
		}
	}
}
