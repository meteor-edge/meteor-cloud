package cli

import (
	"bufio"
	"encoding/base64"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strings"

	"meteorcloud/meteorcli/internal/registry"
)

// Limits checked before anything is sent; the server applies its own
// (STACK_BUNDLE_*), which may be lower.
const (
	maxStackFiles     = 1000
	maxStackFileBytes = 64 << 20
)

// ignoreRule is one line of .dockerignore or .meteorignore.
type ignoreRule struct {
	pattern string
	negate  bool
}

// readIgnore reads the ignore files of the project directory, in this order.
func readIgnore(dir string) ([]ignoreRule, error) {
	var rules []ignoreRule
	for _, name := range []string{".dockerignore", ".meteorignore"} {
		f, err := os.Open(filepath.Join(dir, name))
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return nil, err
		}
		sc := bufio.NewScanner(f)
		for sc.Scan() {
			line := strings.TrimSpace(sc.Text())
			if line == "" || strings.HasPrefix(line, "#") {
				continue
			}
			r := ignoreRule{}
			if strings.HasPrefix(line, "!") {
				r.negate, line = true, strings.TrimSpace(line[1:])
			}
			r.pattern = strings.Trim(path.Clean("/"+line), "/")
			if r.pattern != "" {
				rules = append(rules, r)
			}
		}
		f.Close()
		if err := sc.Err(); err != nil {
			return nil, err
		}
	}
	return rules, nil
}

// ignored is .dockerignore matching: a pattern matches the path or a
// folder it is in; "**" matches any number of folders. The last matching
// rule wins.
func ignored(rules []ignoreRule, rel string) bool {
	out := false
	for _, r := range rules {
		if matchPattern(r.pattern, rel) {
			out = !r.negate
		}
	}
	return out
}

func matchPattern(pattern, rel string) bool {
	parts := strings.Split(rel, "/")
	for end := len(parts); end >= 1; end-- {
		if globParts(strings.Split(pattern, "/"), parts[:end]) {
			return true
		}
	}
	return false
}

func globParts(pattern, name []string) bool {
	if len(pattern) == 0 {
		return len(name) == 0
	}
	if pattern[0] == "**" {
		for i := 0; i <= len(name); i++ {
			if globParts(pattern[1:], name[i:]) {
				return true
			}
		}
		return false
	}
	if len(name) == 0 {
		return false
	}
	if ok, _ := path.Match(pattern[0], name[0]); !ok {
		return false
	}
	return globParts(pattern[1:], name[1:])
}

// stackFiles reads the project files services mount (sources relative to
// dir, files or folders), leaving out what the ignore files name. Links are
// refused: a stack ships regular files only.
func stackFiles(dir string, sources []string) ([]registry.StackFile, error) {
	rules, err := readIgnore(dir)
	if err != nil {
		return nil, err
	}
	found := map[string]string{} // stack path -> file on disk
	// With a "!" rule, a file below an ignored folder may still be wanted:
	// the walk then looks inside ignored folders too.
	negated := false
	for _, r := range rules {
		negated = negated || r.negate
	}
	for _, src := range sources {
		// Only paths inside the project: checked before anything is read.
		if clean := path.Clean(src); src == "" || clean != src || clean == "." || clean == ".." ||
			strings.HasPrefix(clean, "../") || path.IsAbs(clean) || filepath.IsAbs(filepath.FromSlash(clean)) {
			return nil, fmt.Errorf("./%s is not a path inside the project folder", src)
		}
		if ignored(rules, src) {
			return nil, fmt.Errorf("./%s is mounted by a service but .dockerignore or .meteorignore leaves it out", src)
		}
		// No folder on the way may be a link either: it could lead out of the project.
		parts := strings.Split(src, "/")
		for end := 1; end < len(parts); end++ {
			st, err := os.Lstat(filepath.Join(dir, filepath.FromSlash(strings.Join(parts[:end], "/"))))
			if err == nil && st.Mode()&fs.ModeSymlink != 0 {
				return nil, fmt.Errorf("./%s is a link; a stack ships regular files and folders only", strings.Join(parts[:end], "/"))
			}
		}
		root := filepath.Join(dir, filepath.FromSlash(src))
		st, err := os.Lstat(root)
		if err != nil {
			return nil, fmt.Errorf("./%s is mounted but missing: %w", src, err)
		}
		if st.Mode()&fs.ModeSymlink != 0 {
			return nil, fmt.Errorf("./%s is a link; a stack ships regular files and folders only", src)
		}
		if st.Mode().IsRegular() {
			found[src] = root
			continue
		}
		if !st.IsDir() {
			return nil, fmt.Errorf("./%s is not a file or folder", src)
		}
		err = filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
			if err != nil {
				return err
			}
			rel, _ := filepath.Rel(dir, p)
			rel = filepath.ToSlash(rel)
			if p != root && ignored(rules, rel) {
				if d.IsDir() && !negated {
					return filepath.SkipDir
				}
				if !d.IsDir() {
					return nil
				}
			}
			switch {
			case d.IsDir():
				return nil
			case d.Type()&fs.ModeSymlink != 0:
				return fmt.Errorf("./%s is a link; a stack ships regular files only", rel)
			case !d.Type().IsRegular():
				return fmt.Errorf("./%s is not a regular file", rel)
			}
			found[rel] = p
			return nil
		})
		if err != nil {
			return nil, err
		}
	}
	if len(found) > maxStackFiles {
		return nil, fmt.Errorf("the mounted folders hold %d files; a stack ships at most %d (list what to leave out in .meteorignore)", len(found), maxStackFiles)
	}
	paths := make([]string, 0, len(found))
	for p := range found {
		paths = append(paths, p)
	}
	sort.Strings(paths)
	out := make([]registry.StackFile, 0, len(paths))
	for _, p := range paths {
		st, err := os.Stat(found[p])
		if err != nil {
			return nil, err
		}
		if st.Size() > maxStackFileBytes {
			return nil, fmt.Errorf("./%s is %d bytes; too big to ship with a stack (put it in the image)", p, st.Size())
		}
		data, err := os.ReadFile(found[p])
		if err != nil {
			return nil, err
		}
		content := base64.StdEncoding.EncodeToString(data)
		out = append(out, registry.StackFile{Path: p, ContentBase64: &content})
	}
	return out, nil
}

// keptFiles keeps every file of a saved version (a push with --set alone).
func keptFiles(spec map[string]any) []registry.StackFile {
	list, _ := spec["files"].([]any)
	var out []registry.StackFile
	for _, e := range list {
		if m, ok := e.(map[string]any); ok {
			if p, _ := m["path"].(string); p != "" {
				out = append(out, registry.StackFile{Path: p, Keep: true})
			}
		}
	}
	return out
}
