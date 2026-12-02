/* tests/api/test_signature.c
 *
 * flowd_register_tool and flowd_register_model check the signature a
 * host declares against the tool the IR declares, and return R153 on
 * a mismatch.
 *
 *   tool score(id: string, amount: int) -> Decision   deterministic
 *   tool tags(id: string) -> [string]                  pure
 *   tool nested(rows: [[int]]) -> [Decision]           pure
 *   tool ping() -> bool                                deterministic
 *   tool ask(q: string) -> string                      model
 *
 * Exit 0 on success, non-zero on failure (run.sh checks the code).
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "flowd.h"

static int g_fail = 0;
static int g_checks = 0;

static char *t_any(const char *a, char **e, void *u) {
    (void)a; (void)e; (void)u;
    return strdup("{\"approved\":true,\"score\":1}");
}

static const char *IR =
    "{\"ir_version\":\"1.0\",\"types\":[{\"name\":\"Decision\",\"kind\":\"record\",\"fields\":[{\"name\":\"approved\",\"type\":\"bool\"},{\"name\":\"score\",\"type\":\"int\"}]}],"
    "\"tools\":["
    "{\"name\":\"score\",\"input\":[{\"name\":\"id\",\"type\":\"string\"},{\"name\":\"amount\",\"type\":\"int\"}],\"output\":\"Decision\",\"effect\":{\"level\":\"deterministic\"}},"
    "{\"name\":\"tags\",\"input\":[{\"name\":\"id\",\"type\":\"string\"}],\"output\":\"[string]\",\"effect\":{\"level\":\"pure\"}},"
    "{\"name\":\"nested\",\"input\":[{\"name\":\"rows\",\"type\":\"[[int]]\"}],\"output\":\"[Decision]\",\"effect\":{\"level\":\"pure\"}},"
    "{\"name\":\"ping\",\"input\":[],\"output\":\"bool\",\"effect\":{\"level\":\"deterministic\"}},"
    "{\"name\":\"ask\",\"input\":[{\"name\":\"q\",\"type\":\"string\"}],\"output\":\"string\",\"effect\":{\"level\":\"model\",\"model\":\"m-v1\"}}],"
    "\"flows\":[{\"name\":\"f\",\"params\":[{\"name\":\"it\",\"type\":\"string\",\"implicit\":true}],\"output\":\"Decision\",\"bindings\":[],\"return\":{\"kind\":\"call\",\"tool\":\"score\",\"args\":[{\"field\":\"id\",\"value\":{\"kind\":\"path\",\"segments\":[\"it\"]}},{\"field\":\"amount\",\"value\":{\"kind\":\"literal\",\"value\":5,\"type\":\"int\"}}]}}]}";

typedef struct {
    const char *tool;
    const char *sig;
    int         want;     /* expected return code */
} sig_case_t;

static const sig_case_t CASES[] = {
    /* Nothing declared, nothing to check. */
    { "score",  NULL,                                         0 },
    { "score",  "",                                           0 },
    { "score",  "   ",                                        0 },

    /* Matches: types only, with names, and any spacing. */
    { "score",  "(string, int) -> Decision",                  0 },
    { "score",  "(string,int)->Decision",                     0 },
    { "score",  "(id: string, amount: int) -> Decision",      0 },
    { "score",  "  ( id : string ,amount:int )  ->  Decision ", 0 },
    { "score",  "(id: string, int) -> Decision",              0 },
    { "tags",   "(string) -> [string]",                       0 },
    { "tags",   "(id: string) -> [ string ]",                 0 },
    { "nested", "([[int]]) -> [Decision]",                    0 },
    { "nested", "(rows: [[int]]) -> [Decision]",              0 },
    { "ping",   "() -> bool",                                 0 },
    { "ping",   "( )->bool",                                  0 },

    /* Wrong number of parameters. */
    { "score",  "(string) -> Decision",                     153 },
    { "score",  "(string, int, int) -> Decision",           153 },
    { "score",  "() -> Decision",                           153 },
    { "ping",   "(int) -> bool",                            153 },
    /* Wrong parameter type, or the right types in the wrong order. */
    { "score",  "(string, string) -> Decision",             153 },
    { "score",  "(int, string) -> Decision",                153 },
    { "score",  "(string, float) -> Decision",              153 },
    /* Wrong parameter name. */
    { "score",  "(ident: string, amount: int) -> Decision", 153 },
    { "score",  "(amount: string, id: int) -> Decision",    153 },
    /* Wrong output type. */
    { "score",  "(string, int) -> bool",                    153 },
    { "score",  "(string, int) -> [Decision]",              153 },
    { "score",  "(string, int) -> Nope",                    153 },
    /* A list is not its element, at any depth. */
    { "tags",   "(string) -> string",                       153 },
    { "tags",   "([string]) -> [string]",                   153 },
    { "nested", "([int]) -> [Decision]",                    153 },
    { "nested", "([[int]]) -> Decision",                    153 },
    /* Not a signature at all. */
    { "score",  "garbage",                                  153 },
    { "score",  "string, int -> Decision",                  153 },
    { "score",  "(string, int)",                            153 },
    { "score",  "(string, int) Decision",                   153 },
    { "score",  "(string, int) -> ",                        153 },
    { "score",  "(string, int -> Decision",                 153 },
    { "score",  "(string,, int) -> Decision",               153 },
    { "score",  "(string, int,) -> Decision",               153 },
    { "score",  "(string, int) -> Decision extra",          153 },
    { "nested", "([[int]) -> [Decision]",                   153 },
};

static void
check(int cond, const char *what, const char *detail)
{
    g_checks++;
    if (!cond) {
        printf("  FAIL %s (%s)\n", what, detail ? detail : "null");
        g_fail = 1;
    }
}

int main(void) {
    flowd_runtime *rt = flowd_load_ir(IR);
    if (!rt) { printf("  FAIL load\n"); return 1; }

    size_t n = sizeof CASES / sizeof CASES[0];
    for (size_t i = 0; i < n; i++) {
        const sig_case_t *c = &CASES[i];
        flowd_effect_level lvl = strcmp(c->tool, "score") == 0
                              || strcmp(c->tool, "ping") == 0
            ? FLOWD_EFFECT_DETERMINISTIC : FLOWD_EFFECT_PURE;
        int rc = flowd_register_tool(rt, c->tool, lvl, c->sig, t_any, "v1", NULL);
        char label[160];
        snprintf(label, sizeof label, "%s %s -> %d (got %d)", c->tool,
                 c->sig ? c->sig : "NULL", c->want, rc);
        check(rc == c->want, "register_tool", label);
        free(flowd_last_error_json(rt));
    }
    printf("  ok   %zu signatures checked against the IR\n", n);

    /* Models are checked the same way. */
    check(flowd_register_model(rt, "ask", "(string) -> string", t_any, "v1", NULL) == 0,
          "register_model accepts a matching signature", NULL);
    check(flowd_register_model(rt, "ask", "(q: string) -> string", t_any, "v1", NULL) == 0,
          "register_model accepts matching names", NULL);
    check(flowd_register_model(rt, "ask", NULL, t_any, "v1", NULL) == 0,
          "register_model accepts no signature", NULL);
    check(flowd_register_model(rt, "ask", "(string) -> int", t_any, "v1", NULL) == 153,
          "register_model rejects a wrong output", NULL);
    check(flowd_register_model(rt, "ask", "(prompt: string) -> string", t_any, "v1", NULL) == 153,
          "register_model rejects a wrong name", NULL);
    free(flowd_last_error_json(rt));

    /* The other registration codes still come first. */
    check(flowd_register_tool(rt, "nope", FLOWD_EFFECT_PURE, "garbage", t_any, "v1", NULL) == 152,
          "unknown tool is R152 whatever the signature", NULL);
    check(flowd_register_tool(rt, "score", FLOWD_EFFECT_PURE, "garbage", t_any, "v1", NULL) == 151,
          "level mismatch is R151 whatever the signature", NULL);

    /* R153 leaves a message with both signatures. */
    free(flowd_last_error_json(rt));
    int rc = flowd_register_tool(rt, "score", FLOWD_EFFECT_DETERMINISTIC,
                                 "(id: string) -> bool", t_any, "v1", NULL);
    char *err = flowd_last_error_json(rt);
    check(rc == 153 && err && strstr(err, "\"R153\"") && strstr(err, "score")
          && strstr(err, "(id: string) -> bool")
          && strstr(err, "(id: string, amount: int) -> Decision"),
          "R153 names the tool and both signatures", err);
    free(err);
    flowd_destroy(rt);

    /* A rejected registration registers nothing: the flow has no
     * implementation to call. A matching one makes it run. */
    rt = flowd_load_ir(IR);
    if (!rt) { printf("  FAIL reload\n"); return 1; }
    rc = flowd_register_tool(rt, "score", FLOWD_EFFECT_DETERMINISTIC,
                             "(string) -> Decision", t_any, "v1", NULL);
    char *susp = NULL;
    char *out = flowd_run(rt, "\"cust\"", NULL, &susp);
    err = flowd_last_error_json(rt);
    check(rc == 153 && out == NULL && err && strstr(err, "R101"),
          "a rejected implementation is not registered", err ? err : out);
    free(out); free(err);

    rc = flowd_register_tool(rt, "score", FLOWD_EFFECT_DETERMINISTIC,
                             "(id: string, amount: int) -> Decision",
                             t_any, "v1", NULL);
    out = flowd_run(rt, "\"cust\"", NULL, &susp);
    check(rc == 0 && out && strstr(out, "\"approved\":true"),
          "a matching implementation runs", out);
    free(out);
    flowd_destroy(rt);

    if (!g_fail) printf("  ok   %d checks\n", g_checks);
    printf("test_signature: %s\n", g_fail ? "FAIL" : "PASS");
    return g_fail;
}
