/*
 * main.c — command-line entry point for the Flow runtime.
 *
 * The standalone flowd binary exposes these subcommands: `run`
 * (execute a flow from a compiled IR against type-directed stub tools,
 * writing a full trace), `trace` (print a readable view of one
 * recorded run), `rerun` (re-execute a recorded run and write a new
 * trace), `eval` (re-execute every recorded run under a directory and
 * report what changed), `replay` (strict-compare two trace dirs and
 * exit non-zero on any divergence), and `diff` (report per-node
 * differences between two traces). Note that `replay` here only
 * compares existing traces; `rerun` and `eval` are the subcommands
 * that re-execute them, through flowd_replay.
 * Production execution with real tool behavior happens through libflowd,
 * called from a host program or a language binding — the host owns the
 * tool implementations; `run`'s stubs make the flowc -> flowd chain
 * runnable for smoke testing.
 *
 * flowd also exposes two test-only flags that exercise the loader and
 * print an introspection summary of the loaded runtime: `--load-ir
 * <path>` (a human-readable lite dump) and `--canonical-dump <path>`
 * (a byte-deterministic JSON canonical form). The fixture-driven test
 * driver under tests/run.sh uses them; they are not part of the public
 * surface and may change between phases.
 */

#define _XOPEN_SOURCE 700
#include <dirent.h>
#include <errno.h>
#include <limits.h>
#include <unistd.h>
#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>

#include "flowd.h"
#include "adapters/anthropic.h"
#include "ir_load.h"
#include "value.h"
#include "trace.h"
#include "util.h"
#include "stub_host.h"
#include "cjson/cJSON.h"

#define FLOWD_VERSION "0.1.0"

static void
print_help(void)
{
    fputs(
        "usage: flowd <subcommand> [options]\n"
        "\n"
        "subcommands:\n"
        "  doctor        inspect the local proof configuration\n"
        "  prove         run committed checks and seal a proof receipt\n"
        "  verify        verify a proof receipt against the current commit\n"
        "  run           execute a flow from a compiled IR and write a trace\n"
        "  trace         print a readable view of one recorded run\n"
        "  rerun         re-execute a recorded run and write a new trace\n"
        "  eval          re-execute every recorded run and report what changed\n"
        "  replay        strict-compare two trace dirs (exit 1 on any divergence)\n"
        "  diff          compare two traces and report per-node differences\n"
        "\n"
        "run options:\n"
        "  flowd run <ir.json> [--flow NAME] [--input JSON] [--trace-dir DIR]\n"
        "      Executes a flow against stub tool implementations (a default,\n"
        "      type-correct value per declared tool) and writes a full trace.\n"
        "      --flow      flow to run (default: the first flow in the IR)\n"
        "      --input     flow input as JSON (default: a synthesized default)\n"
        "      --trace-dir trace root (default: ./traces)\n"
        "      The flow's own logic runs for real; only the tools are stubbed.\n"
        "      For real tool behavior, link libflowd and register your own.\n"
        "\n"
        "trace:\n"
        "  flowd trace <trace_dir> [--json]\n"
        "      Prints the flow, execution id, status, elapsed time and the\n"
        "      token and cost totals, then every step with its kind, effect\n"
        "      level, tool or model, inputs and output.\n"
        "      --json      print the manifest and node records as JSON\n"
        "\n"
        "rerun:\n"
        "  flowd rerun <ir.json> <trace_dir> [--model ID] [--trace-dir DIR]\n"
        "      Re-executes the run recorded in <trace_dir>, prints its output\n"
        "      and writes a new trace. No tool runs again: every tool step is\n"
        "      restored from the record, so no host is needed.\n"
        "      --model     run the model steps again on this model. Without a\n"
        "                  host, only claude-* models work, through the built-in\n"
        "                  Anthropic adapter, and ANTHROPIC_API_KEY must be set.\n"
        "      --trace-dir root for the new trace (default: ./traces-rerun)\n"
        "\n"
        "eval:\n"
        "  flowd eval <ir.json> <traces_dir> [--model ID] [--trace-dir DIR]\n"
        "             [--json]\n"
        "      Re-executes every completed run under <traces_dir> whose flow\n"
        "      the IR declares, diffs each against its original, and prints\n"
        "      how many runs changed and which steps changed how often.\n"
        "      Exits 0 when nothing changed, 1 when something did, and 2 when\n"
        "      a run could not be replayed.\n"
        "      --model     as for rerun\n"
        "      --trace-dir root for the new traces (default: ./traces-eval)\n"
        "      --json      print the report as JSON\n"
        "\n"
        "replay / diff:\n"
        "  flowd replay <trace_a> <trace_b>   strict compare; exit 1 on divergence\n"
        "  flowd diff   <trace_a> <trace_b>   report per-node divergences as JSON\n"
        "      Both compare two existing trace dirs. Neither runs anything;\n"
        "      use rerun to re-execute a recorded run.\n"
        "\n"
        "options:\n"
        "  --help                  show this help and exit\n"
        "  --version               show version and exit\n"
        "  --load-ir <path>        (test-only) load an IR file and print a\n"
        "                          human-readable introspection summary\n"
        "  --canonical-dump <path> (test-only) load an IR file and print a\n"
        "                          byte-deterministic JSON canonical form\n"
        "                          of the loaded runtime state\n",
        stdout);
}

/* The release archive and source checkout both keep the skill one directory
 * above the binary's directory. Resolve the running image before deriving
 * that location so symlinks and a different working directory work. */
static char *
executable_path(void)
{
#if defined(__APPLE__)
    char path[PATH_MAX];
    uint32_t size = sizeof(path);
    if (_NSGetExecutablePath(path, &size) == 0) return realpath(path, NULL);
#elif defined(__linux__)
    return realpath("/proc/self/exe", NULL);
#endif
    return NULL;
}

static int
cmd_proof(int argc, char **argv)
{
    char *exe = executable_path();
    char script[PATH_MAX];
    char *slash = exe ? strrchr(exe, '/') : NULL;
    if (slash == NULL) {
        free(exe);
        fputs("flowd: cannot resolve the location of the running binary\n", stderr);
        return 2;
    }
    *slash = '\0';
    int n = snprintf(script, sizeof(script), "%s/../skills/flow-prove/scripts/flowd.py", exe);
    free(exe);
    if (n < 0 || (size_t)n >= sizeof(script) || access(script, R_OK) != 0) {
        fputs("flowd: the bundled flow-prove script is missing; install the full Flow archive\n", stderr);
        return 2;
    }

    char **args = calloc((size_t)argc + 5, sizeof(*args));
    const char *path = getenv("PATH");
    char *search = strdup(path ? path : "/usr/bin:/bin");
    if (!args || !search) {
        free(args);
        free(search);
        fputs("flowd: out of memory\n", stderr);
        return 2;
    }
    if (setenv("FLOW_CLI_ENTRYPOINT", "native", 1) != 0) {
        perror("flowd: cannot identify entry point");
        free(args);
        free(search);
        return 2;
    }
    args[1] = "-I"; /* Ignore Python environment and user site imports. */
    args[2] = "-S";
    args[3] = script;
    memcpy(args + 4, argv, (size_t)argc * sizeof(*argv));

    /* Relative PATH entries could select a python3 from the repository
     * being checked. Honor the user's ordered, absolute interpreter paths. */
    char *next = NULL;
    for (char *dir = strtok_r(search, ":", &next); dir; dir = strtok_r(NULL, ":", &next)) {
        if (dir[0] != '/') continue;
        char python[PATH_MAX];
        n = snprintf(python, sizeof(python), "%s/python3", dir);
        if (n < 0 || (size_t)n >= sizeof(python)) continue;
        args[0] = python;
        execv(python, args);
        if (errno != ENOENT && errno != ENOTDIR && errno != EACCES) {
            perror("flowd: cannot run python3");
            free(args);
            free(search);
            return 2;
        }
    }
    free(args);
    free(search);
    fputs("flowd: proof commands require python3 on an absolute PATH entry\n", stderr);
    return 2;
}

/* `run` subcommand — execute a flow end to end against type-directed
 * tool stubs (see the file header). Smoke/dry execution: the tools are
 * stand-ins, but the runtime path it drives (load, bind, eval,
 * gateway/model fallback, trace) is the real one. */

static int
cmd_run(int argc, char **argv)
{
    const char *ir_path   = NULL;
    const char *flow_name = NULL;
    const char *input_arg = NULL;
    const char *trace_dir = "traces";

    for (int i = 0; i < argc; i++) {
        if (strcmp(argv[i], "--flow") == 0 && i + 1 < argc) {
            flow_name = argv[++i];
        } else if (strcmp(argv[i], "--input") == 0 && i + 1 < argc) {
            input_arg = argv[++i];
        } else if (strcmp(argv[i], "--trace-dir") == 0 && i + 1 < argc) {
            trace_dir = argv[++i];
        } else if (argv[i][0] != '-' && ir_path == NULL) {
            ir_path = argv[i];
        } else {
            fprintf(stderr, "flowd run: unexpected argument '%s'\n", argv[i]);
            return 2;
        }
    }
    if (ir_path == NULL) {
        fputs("flowd: run <ir.json> [--flow NAME] [--input JSON] "
              "[--trace-dir DIR]\n", stderr);
        return 2;
    }

    DiagStream *diag = diag_create();
    diag_set_max_errors(diag, 0);
    diag_attach_stderr(diag);
    flowd_runtime *rt = flowd_load_ir_file(ir_path, diag);
    if (rt == NULL) { diag_destroy(diag); return 1; }

    /* Default to flow index 0, which is declaration order (see the
     * help text): the first flow declared in the IR. */
    const flow_t *flow = flow_name ? flowd_flow_by_name(rt, flow_name)
                                   : (flowd_flow_count(rt) > 0
                                      ? flowd_flow_at(rt, 0) : NULL);
    if (flow == NULL) {
        fprintf(stderr, "flowd run: %s\n",
                flow_name ? "no such flow in IR" : "IR declares no flows");
        flowd_destroy(rt); diag_destroy(diag); return 1;
    }

    /* Stub every tool so the flow runs with no host code (see stub_host). */
    flowd_install_stub_host(rt);

    char *input = input_arg ? strdup(input_arg)
                            : flowd_default_input_json(rt, flow);
    fprintf(stderr, "flowd: running flow '%s'  (input: %s)\n",
            flow->name, input);

    char *susp = NULL;
    char *out  = flowd_run_named(rt, flow->name, input, trace_dir, &susp);

    int rc;
    if (out != NULL) {
        printf("%s\n", out);
        fprintf(stderr, "flowd: trace written under %s/%s/\n",
                trace_dir, flow->name);
        free(out);
        rc = 0;
    } else if (susp != NULL) {
        fprintf(stderr, "flowd: flow suspended (token %s); resume via the "
                        "C API (flowd_resume)\n", susp);
        free(susp);
        rc = 0;
    } else {
        char *e = flowd_last_error_json(rt);
        fprintf(stderr, "flowd: run failed: %s\n", e ? e : "(unknown)");
        free(e);
        rc = 1;
    }

    free(input);
    flowd_destroy(rt);
    diag_destroy(diag);
    return rc;
}

/* `trace` subcommand: print one recorded run. Everything printed comes
 * from the trace directory through the trace reader, so the same trace
 * always prints the same bytes. */

/* Longest value printed in the text view. Longer values are cut and
 * marked with their full size; --json always prints them whole. */
#define TRACE_VALUE_MAX 200u

static const char *
json_str(const cJSON *obj, const char *key, const char *dflt)
{
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(obj, key);
    return cJSON_IsString(v) ? cJSON_GetStringValue(v) : dflt;
}

static double
json_num(const cJSON *obj, const char *key)
{
    const cJSON *v = cJSON_GetObjectItemCaseSensitive(obj, key);
    return cJSON_IsNumber(v) ? v->valuedouble : 0.0;
}

/* Print one "    label  value" line. A NULL value prints as a marker.
 * A long value is cut on a UTF-8 character boundary. */
static void
print_value_line(const char *label, const char *value)
{
    if (value == NULL) {
        printf("    %-7s (not recorded)\n", label);
        return;
    }
    size_t len = strlen(value);
    if (len <= TRACE_VALUE_MAX) {
        printf("    %-7s %s\n", label, value);
        return;
    }
    size_t cut = TRACE_VALUE_MAX;
    while (cut > 0 && ((unsigned char)value[cut] & 0xC0u) == 0x80u) cut--;
    printf("    %-7s %.*s ... (%zu bytes)\n", label, (int)cut, value, len);
}

/* The header line of one step: id, kind, effect level, then the tool,
 * model or subflow the step called, and its elapsed time. */
static void
print_step_header(const char *id, const cJSON *node)
{
    printf("%s  %s  %s", id,
           json_str(node, "node_kind", "?"),
           json_str(node, "effect_level", "?"));
    const char *tool     = json_str(node, "tool", NULL);
    const char *model    = json_str(node, "model", NULL);
    const char *provider = json_str(node, "provider", NULL);
    const char *callee   = json_str(node, "callee_flow", NULL);
    if (tool)     printf("  tool %s", tool);
    if (model)    printf("  model %s", model);
    if (provider) printf(" (%s)", provider);
    if (callee)   printf("  flow %s", callee);
    printf("  %.0f ms\n", json_num(node, "elapsed_ms"));
}

static void
print_step(const trace_reader_t *r, const char *id, const cJSON *node)
{
    print_step_header(id, node);

    const cJSON *invs = cJSON_GetObjectItemCaseSensitive(node, "invocations");
    int n_inv = cJSON_IsArray(invs) ? cJSON_GetArraySize(invs) : 0;
    for (int i = 0; i < n_inv; i++) {
        const cJSON *inv = cJSON_GetArrayItem(invs, i);
        if (n_inv > 1) printf("    [%d]\n", i);
        /* The input and output nodes record no inputs. */
        if (cJSON_GetObjectItemCaseSensitive(inv, "inputs") != NULL) {
            char *in = trace_reader_invocation_inputs(r, id, (size_t)i);
            print_value_line("inputs", in);
            free(in);
        }
        char *out = trace_reader_invocation_output(r, id, (size_t)i);
        print_value_line("output", out);
        free(out);
    }

    if (cJSON_GetObjectItemCaseSensitive(node, "tokens_in") != NULL) {
        printf("    %-7s %.0f in, %.0f out, %.4f cents\n", "tokens",
               json_num(node, "tokens_in"), json_num(node, "tokens_out"),
               json_num(node, "cost_cents"));
    }
    const cJSON *rep = cJSON_GetObjectItemCaseSensitive(node, "replay_of");
    if (cJSON_IsObject(rep)) {
        printf("    %-7s %s\n", "replay", json_str(rep, "mode", "?"));
    }
    const cJSON *err = cJSON_GetObjectItemCaseSensitive(node, "errors");
    if (cJSON_IsObject(err)) {
        printf("    %-7s %s\n", "error", json_str(err, "message", "?"));
    }
}

static int
cmd_trace(int argc, char **argv)
{
    const char *dir = NULL;
    bool json = false;

    for (int i = 0; i < argc; i++) {
        if (strcmp(argv[i], "--json") == 0) {
            json = true;
        } else if (argv[i][0] != '-' && dir == NULL) {
            dir = argv[i];
        } else {
            fprintf(stderr, "flowd trace: unexpected argument '%s'\n",
                    argv[i]);
            return 2;
        }
    }
    if (dir == NULL) {
        fputs("flowd: trace <trace_dir> [--json]\n", stderr);
        return 2;
    }

    DiagStream *diag = diag_create();
    diag_attach_stderr(diag);
    trace_reader_t *r = trace_reader_open(dir, "flowd-cli", diag);
    if (r == NULL) { diag_destroy(diag); return 2; }

    /* Load every node record before printing, so a trace with a missing
     * record fails cleanly instead of printing half a view. */
    const cJSON *manifest = trace_reader_manifest(r);
    size_t n = trace_reader_node_count(r);
    cJSON *nodes = cJSON_CreateArray();
    int rc = 0;
    for (size_t i = 0; i < n && rc == 0; i++) {
        char nid[24]; snprintf(nid, sizeof nid, "n%zu", i);
        cJSON *node = trace_reader_node(r, nid);
        if (node == NULL) {
            fprintf(stderr, "flowd trace: %s: cannot read nodes/%s.json "
                            "(manifest lists %zu nodes)\n", dir, nid, n);
            rc = 2;
        } else {
            cJSON_AddItemToArray(nodes, node);
        }
    }

    if (rc == 0 && json) {
        cJSON *doc = cJSON_CreateObject();
        cJSON_AddItemToObject(doc, "manifest", cJSON_Duplicate(manifest, 1));
        cJSON_AddItemToObject(doc, "nodes", nodes);
        nodes = NULL;
        char *text = cJSON_Print(doc);
        if (text) printf("%s\n", text);
        free(text);
        cJSON_Delete(doc);
    } else if (rc == 0) {
        const cJSON *budget =
            cJSON_GetObjectItemCaseSensitive(manifest, "budget_summary");
        printf("flow       %s\n", json_str(manifest, "flow", "?"));
        printf("execution  %s\n", json_str(manifest, "execution_id", "?"));
        printf("status     %s\n", json_str(manifest, "status", "?"));
        printf("elapsed    %.0f ms\n", json_num(manifest, "elapsed_ms"));
        printf("tokens     %.0f in, %.0f out\n",
               json_num(budget, "tokens_in"), json_num(budget, "tokens_out"));
        printf("cost       %.4f cents\n", json_num(budget, "cost_cents"));
        printf("steps      %zu\n", n);
        for (size_t i = 0; i < n; i++) {
            char nid[24]; snprintf(nid, sizeof nid, "n%zu", i);
            putchar('\n');
            print_step(r, nid, cJSON_GetArrayItem(nodes, (int)i));
        }
    }

    cJSON_Delete(nodes);
    trace_reader_close(r);
    diag_destroy(diag);
    return rc;
}

/* `rerun` subcommand: re-execute a recorded run through flowd_replay.
 * The helpers below are also what locate the trace a replay wrote,
 * since flowd_replay returns only the output. */

static char *
path_join(const char *a, const char *b)
{
    size_t la = strlen(a), lb = strlen(b);
    char *p = malloc(la + 1u + lb + 1u);
    if (p == NULL) return NULL;
    memcpy(p, a, la);
    p[la] = '/';
    memcpy(p + la + 1u, b, lb + 1u);
    return p;
}

/* One recorded run on disk: its directory, and the identity of its
 * manifest file. The trace writer puts a manifest in place with a
 * rename, so a new or rewritten trace always has a manifest inode that
 * was not there before. */
typedef struct {
    char *dir;
    dev_t dev;
    ino_t ino;
} run_entry_t;

typedef struct {
    run_entry_t *v;
    size_t       n;
    size_t       cap;
} run_list_t;

static void
run_list_free(run_list_t *l)
{
    for (size_t i = 0; i < l->n; i++) free(l->v[i].dir);
    free(l->v);
    l->v = NULL; l->n = 0; l->cap = 0;
}

/* Add `dir` to the list if it holds a manifest. Takes ownership of
 * `dir`. Returns 1 when added, 0 when `dir` is not a trace. */
static int
run_list_add(run_list_t *l, char *dir)
{
    if (dir == NULL) return 0;
    char *mp = path_join(dir, "manifest.json");
    struct stat st;
    int is_run = mp != NULL && stat(mp, &st) == 0 && S_ISREG(st.st_mode);
    free(mp);
    if (is_run && l->n == l->cap) {
        size_t ncap = l->cap ? l->cap * 2u : 16u;
        run_entry_t *g = realloc(l->v, ncap * sizeof *g);
        if (g == NULL) is_run = 0;
        else { l->v = g; l->cap = ncap; }
    }
    if (!is_run) { free(dir); return 0; }
    l->v[l->n].dir = dir;
    l->v[l->n].dev = st.st_dev;
    l->v[l->n].ino = st.st_ino;
    l->n++;
    return 1;
}

static int
run_entry_cmp(const void *a, const void *b)
{
    return strcmp(((const run_entry_t *)a)->dir,
                  ((const run_entry_t *)b)->dir);
}

/* List the runs under a trace root, sorted by path. The layout is
 * <root>/<flow>/<execution_id>/; a root that is itself one flow's
 * directory (<execution_id>/ directly inside) is accepted too. A
 * missing root lists nothing. */
static void
run_list_scan(run_list_t *l, const char *root)
{
    DIR *d = opendir(root);
    if (d == NULL) return;
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        if (e->d_name[0] == '.') continue;
        char *child = path_join(root, e->d_name);
        if (child == NULL) continue;
        char *keep = strdup(child);
        if (run_list_add(l, keep)) { free(child); continue; }
        DIR *d2 = opendir(child);
        if (d2 != NULL) {
            struct dirent *e2;
            while ((e2 = readdir(d2)) != NULL) {
                if (e2->d_name[0] == '.') continue;
                run_list_add(l, path_join(child, e2->d_name));
            }
            closedir(d2);
        }
        free(child);
    }
    closedir(d);
    if (l->n > 1) qsort(l->v, l->n, sizeof *l->v, run_entry_cmp);
}

/* The trace written under `root` since `before` was listed: the first
 * run whose manifest was not there then. Heap path, or NULL. */
static char *
find_new_run(const run_list_t *before, const char *root)
{
    run_list_t after = {0};
    run_list_scan(&after, root);
    char *found = NULL;
    for (size_t i = 0; i < after.n && found == NULL; i++) {
        bool old = false;
        for (size_t k = 0; k < before->n && !old; k++) {
            old = before->v[k].ino == after.v[i].ino
               && before->v[k].dev == after.v[i].dev
               && strcmp(before->v[k].dir, after.v[i].dir) == 0;
        }
        if (!old) found = strdup(after.v[i].dir);
    }
    run_list_free(&after);
    return found;
}

/* Re-execute the run recorded in `original_dir`, writing the new trace
 * under `new_root`. With `model` NULL every step is restored from the
 * record; with a model id the model steps run again on that model.
 * Returns the output JSON and sets *new_dir to the new trace directory
 * (NULL if none was written). On failure returns NULL and sets *err to
 * the runtime's error JSON. The caller frees all three. */
static char *
rerun_trace(flowd_runtime *rt, const char *flow, const char *original_dir,
            const char *new_root, const char *model,
            char **new_dir, char **err)
{
    *new_dir = NULL;
    *err = NULL;
    run_list_t before = {0};
    run_list_scan(&before, new_root);
    char *out = flowd_replay(rt, flow, original_dir, new_root, model);
    if (out != NULL) *new_dir = find_new_run(&before, new_root);
    else             *err = flowd_last_error_json(rt);
    run_list_free(&before);
    return out;
}

/* Storage for the provider a model replay registers. The runtime
 * borrows the adapter, so this must outlive the runtime. */
typedef struct {
    anthropic_adapter_config_t cfg;
    flowd_provider_adapter_t   adapter;
} cli_provider_t;

/* Register a provider that can serve `model`.
 *
 * The CLI has no host, so it can only offer the provider built into
 * libflowd: the Anthropic adapter. It serves claude-* model ids, needs
 * an API key, sends the step's `prompt` string and returns the reply
 * as a string. Any other model needs a host program that registers its
 * own provider. Returns 0, or -1 after printing the reason. */
static int
cli_register_provider(flowd_runtime *rt, const char *cmd, const char *model,
                      cli_provider_t *p)
{
    memset(p, 0, sizeof *p);
    p->adapter = anthropic_adapter(&p->cfg);
    if (!p->adapter.supports_model(model, p->adapter.user_ctx)) {
        fprintf(stderr,
            "flowd %s: no built-in provider serves model '%s'.\n"
            "A model replay needs a host that registers a provider "
            "(flowd_register_provider).\n"
            "Without a host, flowd can only replay claude-* models, "
            "through its Anthropic adapter.\n", cmd, model);
        return -1;
    }
    const char *key  = getenv("ANTHROPIC_API_KEY");
    const char *base = getenv("ANTHROPIC_BASE_URL");
    if (key == NULL || key[0] == '\0') {
        fprintf(stderr,
            "flowd %s: model '%s' runs through the built-in Anthropic "
            "adapter, which needs ANTHROPIC_API_KEY in the environment.\n",
            cmd, model);
        return -1;
    }
    p->cfg.api_key    = key;
    p->cfg.base_url   = (base != NULL && base[0] != '\0') ? base : NULL;
    p->cfg.timeout_ms = 60000u;
    if (flowd_register_provider(rt, &p->adapter) != 0) {
        fprintf(stderr, "flowd %s: cannot register the Anthropic adapter\n",
                cmd);
        return -1;
    }
    return 0;
}

/* True when `a` and `b` name the same existing directory. */
static bool
same_dir(const char *a, const char *b)
{
    struct stat sa, sb;
    return stat(a, &sa) == 0 && stat(b, &sb) == 0
        && sa.st_dev == sb.st_dev && sa.st_ino == sb.st_ino;
}

/* Read the flow name a trace records. Heap string, or NULL after the
 * reader has reported why the trace cannot be read. */
static char *
recorded_flow_name(const char *trace_dir, DiagStream *diag)
{
    trace_reader_t *r = trace_reader_open(trace_dir, "flowd-cli", diag);
    if (r == NULL) return NULL;
    const char *f = json_str(trace_reader_manifest(r), "flow", NULL);
    char *flow = f ? strdup(f) : NULL;
    if (flow == NULL) {
        fprintf(stderr, "flowd: %s: manifest names no flow\n", trace_dir);
    }
    trace_reader_close(r);
    return flow;
}

static int
cmd_rerun(int argc, char **argv)
{
    const char *ir_path   = NULL;
    const char *original  = NULL;
    const char *model     = NULL;
    const char *trace_dir = "traces-rerun";

    for (int i = 0; i < argc; i++) {
        if (strcmp(argv[i], "--model") == 0 && i + 1 < argc) {
            model = argv[++i];
        } else if (strcmp(argv[i], "--trace-dir") == 0 && i + 1 < argc) {
            trace_dir = argv[++i];
        } else if (argv[i][0] != '-' && ir_path == NULL) {
            ir_path = argv[i];
        } else if (argv[i][0] != '-' && original == NULL) {
            original = argv[i];
        } else {
            fprintf(stderr, "flowd rerun: unexpected argument '%s'\n",
                    argv[i]);
            return 2;
        }
    }
    if (ir_path == NULL || original == NULL) {
        fputs("flowd: rerun <ir.json> <trace_dir> [--model ID] "
              "[--trace-dir DIR]\n", stderr);
        return 2;
    }

    DiagStream *diag = diag_create();
    diag_set_max_errors(diag, 0);
    diag_attach_stderr(diag);
    flowd_runtime *rt = flowd_load_ir_file(ir_path, diag);
    if (rt == NULL) { diag_destroy(diag); return 1; }

    cli_provider_t provider;
    char *flow = recorded_flow_name(original, diag);
    char *out = NULL, *new_dir = NULL, *err = NULL;
    int rc;

    /* <original>/../.. is the root the original was written under.
     * When FLOWD_EXECUTION_ID_SUFFIX pins execution ids (6 bytes or
     * more, as the trace writer requires), a new trace there can get
     * the original's own directory and replace it. Unpinned ids carry
     * a fresh random suffix. */
    char *orig_root = path_join(original, "../..");
    const char *pin = getenv("FLOWD_EXECUTION_ID_SUFFIX");
    bool pinned = pin != NULL && strlen(pin) >= 6u;

    if (flow == NULL) {
        rc = 2;
    } else if (flowd_flow_by_name(rt, flow) == NULL) {
        fprintf(stderr, "flowd rerun: the trace records flow '%s', which "
                        "%s does not declare\n", flow, ir_path);
        rc = 1;
    } else if (pinned && orig_root != NULL && same_dir(orig_root, trace_dir)) {
        fprintf(stderr, "flowd rerun: --trace-dir %s holds the original "
                        "trace and FLOWD_EXECUTION_ID_SUFFIX is set, so the "
                        "new trace could replace it; pick another "
                        "directory\n", trace_dir);
        rc = 2;
    } else if (model != NULL
               && cli_register_provider(rt, "rerun", model, &provider) != 0) {
        rc = 2;
    } else if ((out = rerun_trace(rt, flow, original, trace_dir, model,
                                  &new_dir, &err)) == NULL) {
        fprintf(stderr, "flowd: rerun failed: %s\n", err ? err : "(unknown)");
        rc = 1;
    } else if (new_dir == NULL) {
        fprintf(stderr, "flowd: rerun wrote no trace under %s\n", trace_dir);
        rc = 1;
    } else {
        printf("%s\n", out);
        fflush(stdout);
        fprintf(stderr, "flowd: trace written to %s\n", new_dir);
        rc = 0;
    }

    free(orig_root);
    free(out);
    free(new_dir);
    free(err);
    free(flow);
    flowd_destroy(rt);
    diag_destroy(diag);
    return rc;
}

/* One difference between two traces: where it is, and the JSON object
 * that reports it. */
typedef struct {
    char *path;
    char *json;
} divergence_t;

typedef struct {
    divergence_t *v;
    size_t        n;
    size_t        cap;
} divergence_list_t;

static void
divergence_list_free(divergence_list_t *l)
{
    for (size_t i = 0; i < l->n; i++) {
        free(l->v[i].path);
        free(l->v[i].json);
    }
    free(l->v);
    l->v = NULL; l->n = 0; l->cap = 0;
}

/* printf into a fresh heap string. NULL on failure. */
static char *
fmt_alloc(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(NULL, 0, fmt, ap);
    va_end(ap);
    if (n < 0) return NULL;
    char *out = malloc((size_t)n + 1u);
    if (out == NULL) return NULL;
    va_start(ap, fmt);
    vsnprintf(out, (size_t)n + 1u, fmt, ap);
    va_end(ap);
    return out;
}

/* Append one divergence. Takes ownership of both strings and drops
 * them if either is NULL or the list cannot grow. */
static void
divergence_add(divergence_list_t *l, char *path, char *json)
{
    if (path != NULL && json != NULL && l->n == l->cap) {
        size_t ncap = l->cap ? l->cap * 2u : 8u;
        divergence_t *g = realloc(l->v, ncap * sizeof *g);
        if (g != NULL) { l->v = g; l->cap = ncap; }
    }
    if (path == NULL || json == NULL || l->n == l->cap) {
        free(path); free(json);
        return;
    }
    l->v[l->n].path = path;
    l->v[l->n].json = json;
    l->n++;
}

/* Compare two open traces and list every divergence, manifest fields
 * first and then nodes in execution order. */
static void
compare_traces(const trace_reader_t *ra, const trace_reader_t *rb,
               divergence_list_t *out)
{
    const cJSON *ma = trace_reader_manifest(ra);
    const cJSON *mb = trace_reader_manifest(rb);

    /* Compare one manifest field by its compact-printed JSON: both
     * sides went through the same canonical writer, so a byte strcmp
     * is a structural compare. A missing field reads as the literal
     * "null" so absent-vs-present still registers as a divergence. */
    static const char *const fields[] = {
        "flow", "ir_hash", "input_hash", "output_hash", "status",
        "node_count"
    };
    for (size_t i = 0; i < sizeof fields / sizeof fields[0]; i++) {
        const char *key = fields[i];
        cJSON *va = cJSON_GetObjectItemCaseSensitive(ma, key);
        cJSON *vb = cJSON_GetObjectItemCaseSensitive(mb, key);
        char *sa = va ? cJSON_PrintUnformatted(va) : strdup("null");
        char *sb = vb ? cJSON_PrintUnformatted(vb) : strdup("null");
        if (sa && sb && strcmp(sa, sb) != 0) {
            divergence_add(out, fmt_alloc("manifest.%s", key),
                fmt_alloc("{\"path\": \"manifest.%s\", \"a\": %s, "
                          "\"b\": %s}", key, sa, sb));
        }
        free(sa); free(sb);
    }

    /* Walk nodes pairwise, up to max(na, nb). Both-absent is not a
     * divergence (it just means we've gone past both sides' node
     * counts); one-present-one-absent is a divergence. */
    size_t na = trace_reader_node_count(ra);
    size_t nb = trace_reader_node_count(rb);
    size_t nmax = na > nb ? na : nb;
    for (size_t i = 0; i < nmax; i++) {
        char nid[24]; snprintf(nid, sizeof nid, "n%zu", i);   /* n + up to 20 size_t digits + NUL */
        cJSON *na_j = trace_reader_node(ra, nid);
        cJSON *nb_j = trace_reader_node(rb, nid);
        if (!na_j && !nb_j) continue;
        if (!na_j || !nb_j) {
            divergence_add(out, fmt_alloc("nodes.%s", nid),
                fmt_alloc("{\"path\": \"nodes.%s\", "
                          "\"a_present\": %s, \"b_present\": %s}",
                          nid,
                          na_j ? "true" : "false",
                          nb_j ? "true" : "false"));
            cJSON_Delete(na_j); cJSON_Delete(nb_j);
            continue;
        }
        /* Divergence between two runs shows up in the recorded
         * invocations (the inputs/output JSON of each tool call), so
         * compare that array via the same compact-print-then-strcmp
         * canonicalization as the manifest fields. If a node has no
         * invocations array, fall back to comparing the whole node. */
        cJSON *inva = cJSON_GetObjectItemCaseSensitive(na_j, "invocations");
        cJSON *invb = cJSON_GetObjectItemCaseSensitive(nb_j, "invocations");
        char *sa = cJSON_PrintUnformatted(inva ? inva : na_j);
        char *sb = cJSON_PrintUnformatted(invb ? invb : nb_j);
        if (sa && sb && strcmp(sa, sb) != 0) {
            divergence_add(out, fmt_alloc("nodes.%s.invocations", nid),
                fmt_alloc("{\"path\": \"nodes.%s.invocations\", "
                          "\"a\": %s, \"b\": %s}", nid, sa, sb));
        }
        free(sa); free(sb);
        cJSON_Delete(na_j); cJSON_Delete(nb_j);
    }
}

/* Compare two traces and emit JSON divergences to stdout. Returns
 * the number of divergences (0 = identical), or -1 if a trace could
 * not be read. */
static int
diff_traces(const char *path_a, const char *path_b, bool verbose)
{
    DiagStream *diag = diag_create();
    diag_attach_stderr(diag);

    trace_reader_t *ra = trace_reader_open(path_a, "flowd-cli", diag);
    trace_reader_t *rb = trace_reader_open(path_b, "flowd-cli", diag);
    if (!ra || !rb) {
        if (ra) trace_reader_close(ra);
        if (rb) trace_reader_close(rb);
        diag_destroy(diag);
        return -1;
    }

    divergence_list_t list = {0};
    compare_traces(ra, rb, &list);
    int divergences = (int)list.n;

    fputs("{\n  \"divergences\": [\n", stdout);
    for (size_t i = 0; i < list.n; i++) {
        if (i > 0) fputs(",\n", stdout);
        printf("    %s", list.v[i].json);
    }
    if (list.n > 0) fputc('\n', stdout);
    fputs("  ],\n", stdout);
    printf("  \"divergence_count\": %d\n", divergences);
    fputs("}\n", stdout);

    divergence_list_free(&list);
    trace_reader_close(ra);
    trace_reader_close(rb);

    if (verbose && divergences == 0) {
        fprintf(stderr, "flowd: no divergences "
                        "(manifest fields and recorded invocations match)\n");
    }
    diag_destroy(diag);
    return divergences;
}

/* `eval` subcommand: re-execute every recorded run under a directory,
 * diff each against its original, and report what changed. The report
 * is built as one JSON document; the text view is printed from it. */

/* The last component of a path, ignoring trailing slashes. Heap. */
static char *
path_basename(const char *path)
{
    size_t end = strlen(path);
    while (end > 1 && path[end - 1] == '/') end--;
    size_t start = end;
    while (start > 0 && path[start - 1] != '/') start--;
    char *out = malloc(end - start + 1u);
    if (out == NULL) return NULL;
    memcpy(out, path + start, end - start);
    out[end - start] = '\0';
    return out;
}

/* What a step called: its tool, model or subflow. NULL for the input
 * and output steps. */
static const char *
step_name(const cJSON *node)
{
    const char *name = json_str(node, "tool", NULL);
    if (name == NULL) name = json_str(node, "model", NULL);
    if (name == NULL) name = json_str(node, "callee_flow", NULL);
    return name;
}

/* Count one changed step in the report's steps_changed array. Steps
 * are told apart by flow, node id, kind and name, so the same node id
 * reached on two branches is counted as two steps. */
static void
tally_step(cJSON *steps, const char *flow, const char *node_id,
           const cJSON *node)
{
    const char *kind = json_str(node, "node_kind", "?");
    const char *name = step_name(node);
    cJSON *it = NULL;
    cJSON_ArrayForEach(it, steps) {
        const char *it_name = json_str(it, "name", NULL);
        if (strcmp(json_str(it, "flow", ""), flow) == 0
            && strcmp(json_str(it, "node", ""), node_id) == 0
            && strcmp(json_str(it, "kind", ""), kind) == 0
            && ((it_name == NULL && name == NULL)
                || (it_name != NULL && name != NULL
                    && strcmp(it_name, name) == 0))) {
            cJSON *runs = cJSON_GetObjectItemCaseSensitive(it, "runs");
            cJSON_SetNumberValue(runs, runs->valuedouble + 1.0);
            return;
        }
    }
    it = cJSON_CreateObject();
    cJSON_AddStringToObject(it, "flow", flow);
    cJSON_AddStringToObject(it, "node", node_id);
    cJSON_AddStringToObject(it, "kind", kind);
    if (name != NULL) cJSON_AddStringToObject(it, "name", name);
    cJSON_AddNumberToObject(it, "runs", 1.0);
    cJSON_AddItemToArray(steps, it);
}

/* Totals the report keeps while it walks the runs. */
typedef struct {
    size_t replayed;
    size_t changed;
    size_t output_changed;
    size_t failed;
    size_t skipped;
} eval_totals_t;

/* Diff a replay against its original and record the result on `run`:
 * whether it changed, whether its output changed, and which steps
 * changed. Changed steps are also counted in `steps`. The IR hash is
 * left out: evaluating a new IR against old runs is a normal use, and
 * a different IR alone changes nothing a run produced. */
static void
eval_compare(const trace_reader_t *orig, const char *new_dir,
             const char *flow, cJSON *run, cJSON *steps,
             eval_totals_t *tot, DiagStream *diag)
{
    trace_reader_t *rep = trace_reader_open(new_dir, "flowd-cli", diag);
    if (rep == NULL) {
        cJSON_AddStringToObject(run, "result", "failed");
        cJSON_AddStringToObject(run, "error", "cannot read the new trace");
        tot->failed++;
        return;
    }

    divergence_list_t list = {0};
    compare_traces(orig, rep, &list);

    bool changed = false, output_changed = false;
    cJSON *changed_steps = cJSON_CreateArray();
    for (size_t i = 0; i < list.n; i++) {
        const char *path = list.v[i].path;
        if (strcmp(path, "manifest.ir_hash") == 0) continue;
        changed = true;
        if (strcmp(path, "manifest.output_hash") == 0) output_changed = true;
        if (strncmp(path, "nodes.", 6) != 0) continue;

        /* "nodes.n3" or "nodes.n3.invocations" -> "n3" */
        char nid[24];
        size_t len = strcspn(path + 6, ".");
        if (len >= sizeof nid) len = sizeof nid - 1u;
        memcpy(nid, path + 6, len);
        nid[len] = '\0';

        /* Label the step from the original; a step only the replay
         * has is labelled from the replay. */
        cJSON *node = trace_reader_node(orig, nid);
        if (node == NULL) node = trace_reader_node(rep, nid);
        tally_step(steps, flow, nid, node);
        cJSON_AddItemToArray(changed_steps, cJSON_CreateString(nid));
        cJSON_Delete(node);
    }

    cJSON_AddStringToObject(run, "result", changed ? "changed" : "same");
    cJSON_AddBoolToObject(run, "output_changed", output_changed);
    cJSON_AddItemToObject(run, "steps_changed", changed_steps);
    tot->replayed++;
    if (changed)        tot->changed++;
    if (output_changed) tot->output_changed++;

    divergence_list_free(&list);
    trace_reader_close(rep);
}

/* Replay one recorded run and add its entry to the report. */
static void
eval_one(flowd_runtime *rt, const char *original, const char *trace_dir,
         const char *model, cJSON *runs, cJSON *steps, eval_totals_t *tot,
         DiagStream *diag)
{
    cJSON *run = cJSON_CreateObject();
    cJSON_AddItemToArray(runs, run);
    cJSON_AddStringToObject(run, "original", original);

    trace_reader_t *orig = trace_reader_open(original, "flowd-cli", diag);
    if (orig == NULL) {
        cJSON_AddStringToObject(run, "result", "failed");
        cJSON_AddStringToObject(run, "error", "cannot read the trace");
        tot->failed++;
        return;
    }
    const cJSON *manifest = trace_reader_manifest(orig);
    const char *flow   = json_str(manifest, "flow", "");
    const char *status = json_str(manifest, "status", "");
    cJSON_AddStringToObject(run, "flow", flow);

    /* Only a run that finished has an output to compare against, and
     * only a flow this IR declares can be re-executed with it. */
    char *reason = NULL;
    if (flowd_flow_by_name(rt, flow) == NULL) {
        reason = fmt_alloc("flow '%s' is not in this IR", flow);
    } else if (strcmp(status, "complete") != 0) {
        reason = fmt_alloc("status is '%s', not 'complete'", status);
    }
    if (reason != NULL) {
        cJSON_AddStringToObject(run, "result", "skipped");
        cJSON_AddStringToObject(run, "reason", reason);
        free(reason);
        tot->skipped++;
        trace_reader_close(orig);
        return;
    }

    /* Each replay gets its own root, named after the original's
     * directory, so two replays never land in one directory even when
     * execution ids are pinned. */
    char *base = path_basename(original);
    char *root = base ? path_join(trace_dir, base) : NULL;
    char *new_dir = NULL, *err = NULL;
    char *out = root ? rerun_trace(rt, flow, original, root, model,
                                   &new_dir, &err)
                     : NULL;
    if (out == NULL || new_dir == NULL) {
        cJSON *e = err ? cJSON_Parse(err) : NULL;
        cJSON_AddStringToObject(run, "result", "failed");
        if (e != NULL) cJSON_AddItemToObject(run, "error", e);
        else cJSON_AddStringToObject(run, "error",
                 out ? "the replay wrote no trace" : "the replay failed");
        tot->failed++;
    } else {
        cJSON_AddStringToObject(run, "replay", new_dir);
        eval_compare(orig, new_dir, flow, run, steps, tot, diag);
    }

    free(out); free(new_dir); free(err);
    free(root); free(base);
    trace_reader_close(orig);
}

/* Order for the steps_changed table: by flow, then by node number,
 * then by kind and name. */
static int
step_cmp(const void *a, const void *b)
{
    const cJSON *x = *(cJSON *const *)a;
    const cJSON *y = *(cJSON *const *)b;
    int c = strcmp(json_str(x, "flow", ""), json_str(y, "flow", ""));
    if (c != 0) return c;
    unsigned long nx = strtoul(json_str(x, "node", "n0") + 1, NULL, 10);
    unsigned long ny = strtoul(json_str(y, "node", "n0") + 1, NULL, 10);
    if (nx != ny) return nx < ny ? -1 : 1;
    c = strcmp(json_str(x, "kind", ""), json_str(y, "kind", ""));
    if (c != 0) return c;
    return strcmp(json_str(x, "name", ""), json_str(y, "name", ""));
}

static void
sort_steps(cJSON *steps)
{
    int n = cJSON_GetArraySize(steps);
    if (n < 2) return;
    cJSON **v = malloc((size_t)n * sizeof *v);
    if (v == NULL) return;
    for (int i = 0; i < n; i++) v[i] = cJSON_DetachItemFromArray(steps, 0);
    qsort(v, (size_t)n, sizeof *v, step_cmp);
    for (int i = 0; i < n; i++) cJSON_AddItemToArray(steps, v[i]);
    free(v);
}

/* Print the runs with the given result, one per line, under a heading.
 * Prints nothing when there are none. */
static void
print_runs_with(const cJSON *runs, const char *result, const char *heading)
{
    bool any = false;
    const cJSON *run = NULL;
    cJSON_ArrayForEach(run, runs) {
        if (strcmp(json_str(run, "result", ""), result) != 0) continue;
        if (!any) { printf("\n%s\n", heading); any = true; }
        printf("  %s", json_str(run, "original", "?"));
        if (strcmp(result, "changed") == 0) {
            const cJSON *oc =
                cJSON_GetObjectItemCaseSensitive(run, "output_changed");
            printf("  ->  %s  (%s)", json_str(run, "replay", "?"),
                   cJSON_IsTrue(oc) ? "output changed"
                                    : "steps changed, same output");
        } else if (strcmp(result, "skipped") == 0) {
            printf("  %s", json_str(run, "reason", "?"));
        } else {
            const cJSON *e = cJSON_GetObjectItemCaseSensitive(run, "error");
            char *text = cJSON_IsString(e) ? strdup(cJSON_GetStringValue(e))
                                           : cJSON_PrintUnformatted(e);
            printf("  %s", text ? text : "?");
            free(text);
        }
        putchar('\n');
    }
}

static void
print_eval_text(const cJSON *report)
{
    printf("runs replayed        %.0f\n", json_num(report, "runs_replayed"));
    printf("runs changed         %.0f\n", json_num(report, "runs_changed"));
    printf("runs output changed  %.0f\n",
           json_num(report, "runs_output_changed"));
    printf("runs failed          %.0f\n", json_num(report, "runs_failed"));
    printf("runs skipped         %.0f\n", json_num(report, "runs_skipped"));

    const cJSON *steps =
        cJSON_GetObjectItemCaseSensitive(report, "steps_changed");
    if (cJSON_GetArraySize(steps) > 0) {
        printf("\nsteps changed\n");
        const cJSON *st = NULL;
        cJSON_ArrayForEach(st, steps) {
            const char *name = json_str(st, "name", NULL);
            double n = json_num(st, "runs");
            printf("  %s  %s  %s", json_str(st, "flow", "?"),
                   json_str(st, "node", "?"), json_str(st, "kind", "?"));
            if (name != NULL) printf("  %s", name);
            printf("  %.0f %s\n", n, n == 1.0 ? "run" : "runs");
        }
    }

    const cJSON *runs = cJSON_GetObjectItemCaseSensitive(report, "runs");
    print_runs_with(runs, "changed", "changed runs");
    print_runs_with(runs, "failed",  "failed runs");
    print_runs_with(runs, "skipped", "skipped runs");
}

static int
cmd_eval(int argc, char **argv)
{
    const char *ir_path    = NULL;
    const char *traces_dir = NULL;
    const char *model      = NULL;
    const char *trace_dir  = "traces-eval";
    bool json = false;

    for (int i = 0; i < argc; i++) {
        if (strcmp(argv[i], "--model") == 0 && i + 1 < argc) {
            model = argv[++i];
        } else if (strcmp(argv[i], "--trace-dir") == 0 && i + 1 < argc) {
            trace_dir = argv[++i];
        } else if (strcmp(argv[i], "--json") == 0) {
            json = true;
        } else if (argv[i][0] != '-' && ir_path == NULL) {
            ir_path = argv[i];
        } else if (argv[i][0] != '-' && traces_dir == NULL) {
            traces_dir = argv[i];
        } else {
            fprintf(stderr, "flowd eval: unexpected argument '%s'\n",
                    argv[i]);
            return 2;
        }
    }
    if (ir_path == NULL || traces_dir == NULL) {
        fputs("flowd: eval <ir.json> <traces_dir> [--model ID] "
              "[--trace-dir DIR] [--json]\n", stderr);
        return 2;
    }

    DiagStream *diag = diag_create();
    diag_set_max_errors(diag, 0);
    diag_attach_stderr(diag);
    flowd_runtime *rt = flowd_load_ir_file(ir_path, diag);
    if (rt == NULL) { diag_destroy(diag); return 2; }

    /* Every exit below is 2 unless the runs were replayed: 1 is kept
     * for "something changed", so a CI gate can tell the two apart. */
    cli_provider_t provider;
    run_list_t found = {0};
    /* <traces_dir> may also be one run's own directory. */
    if (!run_list_add(&found, strdup(traces_dir))) {
        run_list_scan(&found, traces_dir);
    }
    int rc = 2;

    if (found.n == 0) {
        fprintf(stderr, "flowd eval: no recorded runs under %s\n",
                traces_dir);
    } else if (same_dir(traces_dir, trace_dir)) {
        fprintf(stderr, "flowd eval: --trace-dir %s holds the original "
                        "traces; pick another directory\n", trace_dir);
    } else if (model == NULL
               || cli_register_provider(rt, "eval", model, &provider) == 0) {
        cJSON *runs  = cJSON_CreateArray();
        cJSON *steps = cJSON_CreateArray();
        eval_totals_t tot = {0};
        for (size_t i = 0; i < found.n; i++) {
            eval_one(rt, found.v[i].dir, trace_dir, model, runs, steps,
                     &tot, diag);
        }
        sort_steps(steps);

        cJSON *report = cJSON_CreateObject();
        cJSON_AddNumberToObject(report, "runs_replayed", (double)tot.replayed);
        cJSON_AddNumberToObject(report, "runs_changed", (double)tot.changed);
        cJSON_AddNumberToObject(report, "runs_output_changed",
                                (double)tot.output_changed);
        cJSON_AddNumberToObject(report, "runs_failed", (double)tot.failed);
        cJSON_AddNumberToObject(report, "runs_skipped", (double)tot.skipped);
        cJSON_AddItemToObject(report, "steps_changed", steps);
        cJSON_AddItemToObject(report, "runs", runs);

        if (json) {
            char *text = cJSON_Print(report);
            if (text) printf("%s\n", text);
            free(text);
        } else {
            print_eval_text(report);
        }
        fflush(stdout);
        cJSON_Delete(report);

        if (tot.failed > 0) {
            fprintf(stderr, "flowd eval: %zu %s could not be replayed\n",
                    tot.failed, tot.failed == 1 ? "run" : "runs");
        } else if (tot.replayed == 0) {
            fprintf(stderr, "flowd eval: no run under %s could be replayed "
                            "with %s\n", traces_dir, ir_path);
        } else {
            rc = tot.changed > 0 ? 1 : 0;
        }
    }

    run_list_free(&found);
    flowd_destroy(rt);
    diag_destroy(diag);
    return rc;
}

/* replay <trace_a> <trace_b>: strict equality. Exit 0 only if no
 * divergences. This only compares; `rerun` is what re-executes a
 * recorded run and writes the trace this is then pointed at. */
static int
cmd_replay(int argc, char **argv)
{
    if (argc < 2) {
        fputs("flowd: replay <original_trace_dir> <new_trace_dir>\n",
              stderr);
        return 2;
    }
    int d = diff_traces(argv[0], argv[1], true);
    if (d < 0) return 2;
    return d == 0 ? 0 : 1;
}

static int
cmd_diff(int argc, char **argv)
{
    if (argc < 2) {
        fputs("flowd: diff <trace_dir_a> <trace_dir_b>\n", stderr);
        return 2;
    }
    int d = diff_traces(argv[0], argv[1], false);
    if (d < 0) return 2;
    return 0;     /* diff always exits 0 unless I/O failed */
}

/* Shared implementation for --load-ir and --canonical-dump (the
 * test-driver hooks for the fixture suite); the only difference is
 * which dump function runs on success. Diagnostics route to stderr via
 * an attached DiagStream so the fixture driver can diff the
 * human-readable error text; dump output goes to stdout. Returns 1 on
 * load failure (R150, missing fields, malformed JSON). A genuinely
 * fatal condition (file I/O, OOM) exits via the util fatal-exit
 * helpers with their documented codes. */
typedef void (*dump_fn)(const flowd_runtime *, FILE *);

static int
cmd_load_and_dump(const char *path, dump_fn dump)
{
    DiagStream *diag = diag_create();
    diag_set_max_errors(diag, 0);     /* unlimited */
    diag_attach_stderr(diag);

    flowd_runtime *rt = flowd_load_ir_file(path, diag);
    int rc = 0;
    if (!rt) {
        rc = 1;
    } else {
        dump(rt, stdout);
        flowd_destroy(rt);
    }
    diag_destroy(diag);
    return rc;
}

static int
cmd_load_ir(const char *path)
{
    return cmd_load_and_dump(path, flowd_canonical_dump_lite);
}

static int
cmd_canonical_dump(const char *path)
{
    return cmd_load_and_dump(path, flowd_canonical_dump_json);
}

int
main(int argc, char **argv)
{
    if (argc < 2 || strcmp(argv[1], "--help") == 0
                 || strcmp(argv[1], "-h")     == 0) {
        print_help();
        return argc < 2 ? 1 : 0;
    }
    if (strcmp(argv[1], "--version") == 0) {
        printf("flowd %s\n", FLOWD_VERSION);
        return 0;
    }
    if (strcmp(argv[1], "--load-ir") == 0) {
        if (argc < 3) {
            fputs("flowd: --load-ir requires a path argument\n", stderr);
            return 2;
        }
        return cmd_load_ir(argv[2]);
    }
    if (strcmp(argv[1], "--canonical-dump") == 0) {
        if (argc < 3) {
            fputs("flowd: --canonical-dump requires a path argument\n",
                  stderr);
            return 2;
        }
        return cmd_canonical_dump(argv[2]);
    }
    if (strcmp(argv[1], "prove") == 0 || strcmp(argv[1], "verify") == 0 ||
        strcmp(argv[1], "doctor") == 0) {
        return cmd_proof(argc - 1, argv + 1);
    }
    if (strcmp(argv[1], "run") == 0) {
        return cmd_run(argc - 2, argv + 2);
    }
    if (strcmp(argv[1], "trace") == 0) {
        return cmd_trace(argc - 2, argv + 2);
    }
    if (strcmp(argv[1], "rerun") == 0) {
        return cmd_rerun(argc - 2, argv + 2);
    }
    if (strcmp(argv[1], "eval") == 0) {
        return cmd_eval(argc - 2, argv + 2);
    }
    if (strcmp(argv[1], "replay") == 0) {
        return cmd_replay(argc - 2, argv + 2);
    }
    if (strcmp(argv[1], "diff") == 0) {
        return cmd_diff(argc - 2, argv + 2);
    }
    fprintf(stderr, "flowd: unknown subcommand: %s\n", argv[1]);
    print_help();
    return 1;
}
