package main

import (
	"fmt"
	"log"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"time"
)

const (
	port     = "3001"
	filesDir = "files"
)

var (
	fileRe   = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)
	fileRoot = func() string { return filesDir }()
)

func main() {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", handleHealth)
	mux.HandleFunc("GET /files/{filename}", handleDownload)

	srv := &http.Server{
		Addr:              ":" + port,
		Handler:           mux,
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       2 * time.Minute,
	}
	log.Printf("single-node file server listening on http://0.0.0.0:%s (files dir: %s)", port, fileRoot)
	log.Fatal(srv.ListenAndServe())
}

func handleHealth(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "text/plain")
	w.WriteHeader(http.StatusOK)
	fmt.Fprintln(w, "ok")
}

func handleDownload(w http.ResponseWriter, r *http.Request) {
	filename := r.PathValue("filename")
	if !fileRe.MatchString(filename) || filename == "." || filename == ".." {
		http.Error(w, "invalid filename", http.StatusBadRequest)
		return
	}

	// filename contains no path separators (regexp), so filepath.Join
	// cannot escape the files root; this is a defensive final check.
	rootAbs, _ := filepath.Abs(fileRoot)
	abs := filepath.Join(rootAbs, filename)
	if filepath.Dir(abs) != rootAbs {
		http.Error(w, "invalid filename", http.StatusBadRequest)
		return
	}

	f, err := os.Open(abs)
	if err != nil {
		if os.IsNotExist(err) {
			http.Error(w, "file not found", http.StatusNotFound)
			return
		}
		http.Error(w, "server error", http.StatusInternalServerError)
		return
	}
	defer f.Close()

	info, err := f.Stat()
	if err != nil {
		http.Error(w, "server error", http.StatusInternalServerError)
		return
	}
	// ServeContent streams the file without loading it into RAM,
	// supports Range requests and uses sendfile(2) where possible.
	http.ServeContent(w, r, info.Name(), info.ModTime(), f)
}
