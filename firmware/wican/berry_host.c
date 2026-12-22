/*
 * Runs a WiCAN Pro script (Berry) on a PC, for the tests.
 *
 *   berry_host prelude.be script.be
 *
 * The WiCAN's own functions (flash_*, sleep_ms, ...) are defined by the
 * prelude on top of one native function, _host(text) -> text: it writes the
 * line to stdout and reads the answer from stdin. tests/wican_host.py is the
 * other end. Exit code 0 = the script ended well, 1 = it raised.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "berry.h"

static char *g_line;
static size_t g_cap;

static int host_call(bvm *vm)
{
    ssize_t n;
    fputs(be_tostring(vm, 1), stdout);
    fputc('\n', stdout);
    fflush(stdout);
    n = getline(&g_line, &g_cap, stdin);
    if (n <= 0) exit(9);                 /* the test pulled the plug */
    if (g_line[n - 1] == '\n') n--;
    be_pushnstring(vm, g_line, (size_t)n);
    be_return(vm);
}

static char *slurp(const char *path, size_t *len)
{
    FILE *f = fopen(path, "rb");
    char *buf;
    long n;
    if (!f) { perror(path); exit(2); }
    fseek(f, 0, SEEK_END);
    n = ftell(f);
    rewind(f);
    buf = malloc((size_t)n + 1);
    if (!buf || fread(buf, 1, (size_t)n, f) != (size_t)n) { perror(path); exit(2); }
    fclose(f);
    *len = (size_t)n;
    return buf;
}

int main(int argc, char **argv)
{
    bvm *vm = be_vm_new();
    int i;
    if (argc < 3) { fprintf(stderr, "berry_host prelude.be script.be\n"); return 2; }
    be_regfunc(vm, "_host", host_call);
    for (i = 1; i < argc; i++) {
        size_t len;
        char *src = slurp(argv[i], &len);
        int r = be_loadbuffer(vm, argv[i], src, len);
        free(src);
        if (r == 0) r = be_pcall(vm, 0);
        if (r != 0) {
            fprintf(stderr, "%s\n", be_tostring(vm, -1));
            be_dumpexcept(vm);
            return 1;
        }
        be_pop(vm, 1);
    }
    be_vm_delete(vm);
    return 0;
}
