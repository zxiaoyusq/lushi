/* Keep the Finder process inside the app bundle so AppKit and macOS permissions
 * can associate the Tk window with the same app that posts Quartz events. */
#include <dlfcn.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

static void resource_path(char *out, const char *contents, const char *suffix) {
    int count = snprintf(out, PATH_MAX, "%s/Resources/%s", contents, suffix);
    if (count < 0 || count >= PATH_MAX) {
        fputs("App bundle path is too long\n", stderr);
        exit(1);
    }
}

int main(int argc, char **argv) {
    char program[PATH_MAX], contents[PATH_MAX], library[PATH_MAX], home[PATH_MAX];
    char launcher[PATH_MAX], tcl[PATH_MAX], tk[PATH_MAX], certs[PATH_MAX];
    uint32_t size = sizeof(program);
    if (_NSGetExecutablePath(program, &size) || !realpath(program, contents)) return 1;
    for (int i = 0; i < 2; i++) {
        char *separator = strrchr(contents, '/');
        if (!separator) return 1;
        *separator = '\0';
    }
    resource_path(home, contents, "python");
    resource_path(library, contents, "python/lib/libpython3.11.dylib");
    resource_path(launcher, contents, "run.py");
    resource_path(tcl, contents, "python/lib/tcl9.0");
    resource_path(tk, contents, "python/lib/tk9.0");
    resource_path(certs, contents, "python/lib/python3.11/site-packages/pip/_vendor/certifi/cacert.pem");
    setenv("TCL_LIBRARY", tcl, 1);
    setenv("TK_LIBRARY", tk, 1);
    setenv("SSL_CERT_FILE", certs, 1);
    void *python = dlopen(library, RTLD_NOW | RTLD_GLOBAL);
    if (!python) {
        fprintf(stderr, "Cannot load bundled Python: %s\n", dlerror());
        return 1;
    }
    wchar_t *(*decode)(const char *, size_t *) = dlsym(python, "Py_DecodeLocale");
    void (*set_home)(const wchar_t *) = dlsym(python, "Py_SetPythonHome");
    int (*run)(int, char **) = dlsym(python, "Py_BytesMain");
    if (!decode || !set_home || !run) return 1;
    wchar_t *prefix = decode(home, NULL);
    if (!prefix) return 1;
    set_home(prefix);

    char **args = calloc((size_t)argc + 8, sizeof(*args));
    if (!args) return 1;
    int n = 0;
    args[n++] = program;
    args[n++] = "-I";
    args[n++] = "-B";
    args[n++] = "-c";
    args[n++] = "import os,sys,runpy; sys.argv=sys.argv[1:]; "
                "sys._MEIPASS=os.path.dirname(sys.argv[0]); "
                "sys.path.insert(0,sys._MEIPASS); sys.frozen=True; "
                "runpy.run_path(sys.argv[0],run_name='__main__')";
    args[n++] = launcher;
    for (int i = 1; i < argc; i++) {
        if (strncmp(argv[i], "-psn_", 5) != 0) args[n++] = argv[i];
    }
    return run(n, args);
}
