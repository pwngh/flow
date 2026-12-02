/* tests/api/test_cli_model.c
 *
 * Model replay from the command line (rerun and eval), end to end,
 * against the local mock server. The flowd binary has no host, so
 * `--model` goes through the Anthropic adapter built into libflowd.
 * Covers:
 *
 *   1. `flowd rerun --model` re-invokes the model step: the request
 *      reaches the server with the recorded prompt and the new model
 *      id, and the reply becomes the run's output.
 *   2. The new trace marks the model step as re-invoked and names the
 *      provider.
 *   3. The API key from the environment is in no file of the new trace.
 *   4. A provider error makes rerun exit 1.
 *   5. `flowd eval --model` replays the recorded run on the model,
 *      reports the model step and the output as changed, and exits 1.
 *
 * Runs ./flowd, so it must be started from the flowd/ directory, as
 * tests/run.sh does. Exit 0 on success, non-zero on failure.
 */

#include "mock_server.h"

#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

/* These tests join short, controlled fixture paths with readdir() names. gcc
 * can't bound a dirent name, so it flags the snprintf path-builds below with
 * -Wformat-truncation though the buffers are amply sized for any real path.
 * Silence that one false alarm (gcc only; clang has no such warning). */
#if defined(__GNUC__) && !defined(__clang__)
#pragma GCC diagnostic ignored "-Wformat-truncation"
#endif

#define WORK     "/tmp/flowd-test-cli-model"
#define IR_PATH  WORK "/chat.ir.json"
#define ORIG     WORK "/orig"
#define ORIG_RUN ORIG "/chat/exec_1970_01_01_abcdef"
#define MODEL    "claude-3-5-sonnet"
#define KEY      "sk-CLI-CANARY-1234567890"

static int g_pass = 0;
static int g_fail = 0;
static void ok(const char *n) { printf("  ok %s\n", n); g_pass++; }
static void fail(const char *n, const char *d) {
    printf("not ok %s\n    %s\n", n, d ? d : "(no detail)"); g_fail++;
}

/* Remove a tree without following symlinks: a link is removed, never
 * the files it points at. */
static void
rm_rf(const char *path)
{
    struct stat st;
    if (lstat(path, &st) != 0) return;
    if (!S_ISDIR(st.st_mode)) { unlink(path); return; }
    DIR *d = opendir(path);
    if (!d) return;
    struct dirent *de;
    while ((de = readdir(d))) {
        if (!strcmp(de->d_name, ".") || !strcmp(de->d_name, "..")) continue;
        char c[1024]; snprintf(c, sizeof c, "%s/%s", path, de->d_name);
        rm_rf(c);
    }
    closedir(d); rmdir(path);
}

/* A tool `ask` with effect model("claude-3-5-sonnet") and a flow that
 * returns its answer. (prompt: string) -> string is the shape the
 * built-in adapter serves. */
static const char *IR =
    "{\"ir_version\":\"1.0\",\"types\":[],"
    " \"tools\":[{\"name\":\"ask\","
    "  \"input\":[{\"name\":\"prompt\",\"type\":\"string\"}],"
    "  \"output\":\"string\","
    "  \"effect\":{\"level\":\"model\","
    "              \"model\":\"" MODEL "\"}}],"
    " \"flows\":[{\"name\":\"chat\","
    "  \"params\":[{\"name\":\"prompt\",\"type\":\"string\","
    "               \"implicit\":false}],"
    "  \"output\":\"string\",\"bindings\":[],"
    "  \"return\":{\"kind\":\"call\",\"tool\":\"ask\","
    "   \"args\":[{\"field\":\"prompt\","
    "     \"value\":{\"kind\":\"path\",\"segments\":[\"prompt\"]}}]}}]}";

/* A 200 response shaped like the Messages API. */
static const char *REPLY_OK =
    "HTTP/1.1 200 OK\r\n"
    "Content-Type: application/json\r\n"
    "Content-Length: 209\r\n"
    "\r\n"
    "{\"id\":\"msg_xx\",\"type\":\"message\",\"role\":\"assistant\","
    "\"model\":\"claude-3-5-sonnet\","
    "\"content\":[{\"type\":\"text\","
    "\"text\":\"The capital is Paris.\"}],"
    "\"stop_reason\":\"end_turn\","
    "\"usage\":{\"input_tokens\":7,\"output_tokens\":12}}";

/* A 401: an application error the gateway does not retry. */
static const char *REPLY_401 =
    "HTTP/1.1 401 Unauthorized\r\n"
    "Content-Type: application/json\r\n"
    "Content-Length: 2\r\n"
    "\r\n"
    "{}";

/* Run a shell command. Stores its stdout in `out` and returns its exit
 * code, or -1 if it could not be run. */
static int
run_cmd(const char *cmd, char *out, size_t cap)
{
    out[0] = '\0';
    FILE *fp = popen(cmd, "r");
    if (!fp) return -1;
    size_t len = fread(out, 1, cap - 1u, fp);
    out[len] = '\0';
    int st = pclose(fp);
    return (st != -1 && WIFEXITED(st)) ? WEXITSTATUS(st) : -1;
}

/* Point the CLI's built-in adapter at a mock server. */
static void
aim_at(const mock_server_t *srv)
{
    char base_url[64];
    snprintf(base_url, sizeof base_url,
             "http://127.0.0.1:%u", mock_server_port(srv));
    setenv("ANTHROPIC_BASE_URL", base_url, 1);
}

/* A failed check after which the mock server may never have been
 * called. mock_server_stop would then wait forever, so stop here. */
static void
bail(const char *name, const char *detail)
{
    fail(name, detail);
    printf("\n%d passed, %d failed\n", g_pass, g_fail);
    exit(1);
}

static void
test_rerun_model(void)
{
    char out[4096], cmd[1024], detail[4300];

    mock_server_t *srv = mock_server_start(REPLY_OK);
    if (!srv) { fail("rerun/mock-start", "could not bind"); return; }
    aim_at(srv);

    snprintf(cmd, sizeof cmd,
             "./flowd rerun %s %s --model %s --trace-dir %s/new 2>%s/err",
             IR_PATH, ORIG_RUN, MODEL, WORK, WORK);
    int rc = run_cmd(cmd, out, sizeof out);
    if (rc != 0) {
        snprintf(detail, sizeof detail, "exit %d, stdout=%s", rc, out);
        bail("rerun/exit-0", detail);
    }
    ok("rerun/exit-0");

    if (strcmp(out, "\"The capital is Paris.\"\n") == 0) {
        ok("rerun/output-is-model-reply");
    } else {
        fail("rerun/output-is-model-reply", out);
    }

    /* The CLI got its reply, so the server has seen its one client. */
    mock_server_wait(srv);
    const mock_capture_t *cap = mock_server_captured(srv);
    if (cap && cap->body && strstr(cap->body, "\"capital of France?\"")) {
        ok("rerun/recorded-prompt-sent");
    } else {
        fail("rerun/recorded-prompt-sent",
             cap && cap->body ? cap->body : "(no body)");
    }
    if (cap && cap->body && strstr(cap->body, "\"model\":\"" MODEL "\"")) {
        ok("rerun/model-id-sent");
    } else {
        fail("rerun/model-id-sent",
             cap && cap->body ? cap->body : "(no body)");
    }
    mock_server_stop(srv);

    /* The new trace: n1 is the model step. */
    rc = run_cmd("cat " WORK "/new/chat/exec_1970_01_01_abcdef/nodes/n1.json",
                 out, sizeof out);
    if (rc == 0 && strstr(out, "\"mode\": \"re_invoked\"")) {
        ok("rerun/trace-marks-re-invoked");
    } else {
        fail("rerun/trace-marks-re-invoked", out);
    }
    if (rc == 0 && strstr(out, "\"provider\": \"anthropic\"")
                && strstr(out, "\"tokens_in\": 7")) {
        ok("rerun/trace-names-provider-and-usage");
    } else {
        fail("rerun/trace-names-provider-and-usage", out);
    }

    rc = run_cmd("grep -rq '" KEY "' " WORK "/new && echo FOUND || echo CLEAN",
                 out, sizeof out);
    if (rc == 0 && strstr(out, "CLEAN")) ok("rerun/no-key-in-trace");
    else fail("rerun/no-key-in-trace", out);
}

static void
test_rerun_provider_error(void)
{
    char out[4096], cmd[1024], detail[4300];

    mock_server_t *srv = mock_server_start(REPLY_401);
    if (!srv) { fail("rerun-401/mock-start", "could not bind"); return; }
    aim_at(srv);

    snprintf(cmd, sizeof cmd,
             "./flowd rerun %s %s --model %s --trace-dir %s/bad 2>&1",
             IR_PATH, ORIG_RUN, MODEL, WORK);
    int rc = run_cmd(cmd, out, sizeof out);
    if (rc == 1 && strstr(out, "rerun failed")) {
        ok("rerun-401/exit-1");
    } else {
        snprintf(detail, sizeof detail, "exit %d, output=%s", rc, out);
        bail("rerun-401/exit-1", detail);
    }
    if (strstr(out, KEY) == NULL) ok("rerun-401/no-key-in-error");
    else fail("rerun-401/no-key-in-error", out);
    mock_server_stop(srv);
}

static void
test_eval_model(void)
{
    char out[4096], cmd[1024], detail[4300];

    mock_server_t *srv = mock_server_start(REPLY_OK);
    if (!srv) { fail("eval/mock-start", "could not bind"); return; }
    aim_at(srv);

    snprintf(cmd, sizeof cmd,
             "./flowd eval %s %s --model %s --trace-dir %s/eval --json "
             "2>%s/err", IR_PATH, ORIG, MODEL, WORK, WORK);
    int rc = run_cmd(cmd, out, sizeof out);
    if (rc != 1) {
        snprintf(detail, sizeof detail, "exit %d, stdout=%s", rc, out);
        bail("eval/exit-1-on-change", detail);
    }
    ok("eval/exit-1-on-change");
    mock_server_stop(srv);

    /* cJSON prints one tab between a key and its value. */
    if (strstr(out, "\"runs_replayed\":\t1,")
        && strstr(out, "\"runs_changed\":\t1,")
        && strstr(out, "\"runs_output_changed\":\t1,")
        && strstr(out, "\"runs_failed\":\t0,")) {
        ok("eval/counts-one-changed-run");
    } else {
        fail("eval/counts-one-changed-run", out);
    }
    if (strstr(out, "\"node\":\t\"n1\"")
        && strstr(out, "\"kind\":\t\"model_call\"")
        && strstr(out, "\"name\":\t\"" MODEL "\"")) {
        ok("eval/names-the-model-step");
    } else {
        fail("eval/names-the-model-step", out);
    }
    if (strstr(out, "\"steps_changed\":\t[\"n1\", \"n2\"]")) {
        ok("eval/run-lists-changed-steps");
    } else {
        fail("eval/run-lists-changed-steps", out);
    }
}

int
main(void)
{
    char out[4096];

    rm_rf(WORK);
    mkdir(WORK, 0755);
    setenv("FLOWD_EXECUTION_ID_SUFFIX", "abcdef", 1);
    setenv("SOURCE_DATE_EPOCH", "0", 1);
    setenv("ANTHROPIC_API_KEY", KEY, 1);

    FILE *fp = fopen(IR_PATH, "wb");
    if (!fp) { fail("setup/write-ir", IR_PATH); return 1; }
    fputs(IR, fp);
    fclose(fp);

    /* Record the original with the stub host: the model step answers
     * with the empty string. */
    int rc = run_cmd("./flowd run " IR_PATH
                     " --input '{\"prompt\":\"capital of France?\"}'"
                     " --trace-dir " ORIG " 2>/dev/null",
                     out, sizeof out);
    if (rc == 0 && strcmp(out, "\"\"\n") == 0) {
        ok("setup/record-original");
    } else {
        fail("setup/record-original", out);
        return 1;
    }

    test_rerun_model();
    test_rerun_provider_error();
    test_eval_model();

    printf("\n%d passed, %d failed\n", g_pass, g_fail);
    return g_fail == 0 ? 0 : 1;
}
