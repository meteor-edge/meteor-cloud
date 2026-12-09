package registry

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func stackServer(t *testing.T) (Account, *[]string) {
	t.Helper()
	var seen []string
	mux := http.NewServeMux()
	srv := httptest.NewServer(mux)
	t.Cleanup(srv.Close)
	host := strings.TrimPrefix(srv.URL, "http://")
	mux.HandleFunc("/v2/", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("WWW-Authenticate", `Bearer realm="`+srv.URL+`/api/v1/registry/token",service="x"`)
		w.WriteHeader(401)
	})
	mux.HandleFunc("/api/v1/registry/stacks", func(w http.ResponseWriter, r *http.Request) {
		_, pw, _ := r.BasicAuth()
		seen = append(seen, r.Method+" "+r.URL.Path+" "+pw)
		switch {
		case pw == "rgt_push":
			w.WriteHeader(403)
			_, _ = w.Write([]byte(`{"error":{"code":"stack_push_not_allowed","message":"This registry token cannot save stacks."}}`))
		case pw != "rgt_stack":
			w.WriteHeader(401)
		case r.Method == http.MethodGet:
			_, _ = w.Write([]byte(`[{"name":"shop","version":"2"}]`))
		default:
			var save StackSave
			_ = json.NewDecoder(r.Body).Decode(&save)
			if r.Header.Get("Content-Type") != "application/json" || save.Services[0]["name"] != "web" {
				w.WriteHeader(422)
				_, _ = w.Write([]byte(`{"error":{"code":"validation_error","message":"services.0.name: bad"}}`))
				return
			}
			w.WriteHeader(201)
			_, _ = w.Write([]byte(`{"artifact":{"name":"shop","version":"3"},"compose":"services: {}","warnings":[{"code":"x","message":"y"}]}`))
		}
	})
	mux.HandleFunc("/api/v1/registry/stacks/", func(w http.ResponseWriter, r *http.Request) {
		seen = append(seen, r.Method+" "+r.URL.EscapedPath())
		if r.URL.Path != "/api/v1/registry/stacks/shop" {
			w.WriteHeader(404)
			_, _ = w.Write([]byte(`{"error":{"code":"stack_not_found","message":"There is no stack named x."}}`))
			return
		}
		_, _ = w.Write([]byte(`{"name":"shop","version":"2","spec":{"project_name":"shop"}}`))
	})
	return Account{Host: host, Namespace: "acme", Token: "rgt_stack"}, &seen
}

func TestStacks(t *testing.T) {
	ctx := context.Background()
	a, seen := stackServer(t)
	s, err := NewStacks(ctx, a)
	if err != nil {
		t.Fatal(err)
	}
	list, err := s.List(ctx)
	if err != nil || len(list) != 1 || list[0].Version != "2" {
		t.Fatalf("%v %v", list, err)
	}
	got, err := s.Get(ctx, "shop")
	if err != nil || got.Spec["project_name"] != "shop" {
		t.Fatalf("%v %v", got, err)
	}
	if _, err := s.Get(ctx, "a b/c"); !errors.Is(err, ErrNoStack) {
		t.Errorf("err %v", err)
	}
	saved, err := s.Push(ctx, StackSave{Name: "shop", Services: []map[string]any{{"name": "web", "image": "nginx"}}})
	if err != nil || saved.Artifact.Version != "3" || saved.Warnings[0].Message != "y" {
		t.Fatalf("%+v %v", saved, err)
	}
	if _, err := s.Push(ctx, StackSave{Name: "shop", Services: []map[string]any{{"name": "x"}}}); err == nil || err.Error() != "services.0.name: bad" {
		t.Errorf("err %v", err)
	}
	if (*seen)[2] != "GET /api/v1/registry/stacks/a%20b%2Fc" {
		t.Errorf("escaped path %v", *seen)
	}
	s.Account.Token = "rgt_push"
	if _, err := s.List(ctx); err == nil || !strings.Contains(err.Error(), "cannot save stacks") {
		t.Errorf("err %v", err)
	}
	s.Account.Token = "rgt_other"
	if _, err := s.List(ctx); err == nil || !strings.Contains(err.Error(), "meteorcli login") {
		t.Errorf("err %v", err)
	}
}
