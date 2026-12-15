from server.web.program_repair import ensure_testlib_registration

BAD_GEN = '''#include "testlib.h"
#include <bits/stdc++.h>
using namespace std;
int main(int argc,char**argv){
    rnd.setSeed(1);
    printf("1\\n");
    return 0;
}
'''

BAD_MAIN = '''#include "testlib.h"
int main(){
    printf("1\\n");
    return 0;
}
'''


def test_moves_testlib_ahead_of_other_headers():
    source = '#include <bits/stdc++.h>\n#include "testlib.h"\nint main(int argc, char* argv[]) {\n    registerGen(argc, argv, 1);\n    return 0;\n}\n'
    fixed = ensure_testlib_registration(source, "generator")
    assert fixed.index("testlib.h") < fixed.index("bits/stdc++.h")


def test_injects_register_gen_when_missing():
    fixed = ensure_testlib_registration(BAD_GEN, "generator")
    assert "registerGen(argc, argv, 1);" in fixed
    assert fixed.index("registerGen") < fixed.index("rnd.setSeed")


def test_upgrades_empty_main_signature():
    fixed = ensure_testlib_registration(BAD_MAIN, "generator")
    assert "int main(int argc, char* argv[])" in fixed
    assert "registerGen(argc, argv, 1);" in fixed


def test_leaves_valid_validator_alone():
    source = '''#include "testlib.h"
int main(int argc, char* argv[]) {
    registerValidation(argc, argv);
    inf.readInt();
    inf.readEoln();
    inf.readEof();
}
'''
    assert ensure_testlib_registration(source, "validator") == source


def test_read_token_loop_consumes_separator():
    from server.web.program_repair import ensure_validator_token_separators
    source = '''#include "testlib.h"
long long readStrictInt() { return inf.readToken().size(); }
int main(int argc, char* argv[]) {
    registerValidation(argc, argv);
    readStrictInt();
    readStrictInt();
    inf.readEof();
}
'''
    fixed = ensure_validator_token_separators(source)
    assert "__gd_nextToken()" in fixed
    assert "__gd_readEof()" in fixed
    assert "inf.readToken()" in fixed  # kept inside the helper
    assert fixed.count("__gd_nextToken()") >= 2
    untouched = ensure_validator_token_separators(fixed)
    assert untouched == fixed


def test_layout_checks_are_removed_and_blanks_are_skipped():
    from server.web.program_repair import ensure_validator_token_separators
    source = '''#include "testlib.h"
int main(int argc, char* argv[]) {
    registerValidation(argc, argv);
    inf.strict = true;
    inf.readInt(1, 10, "n");
    inf.readEoln();
    inf.readSpace();
    inf.readToken();
    inf.readEof();
}
'''
    fixed = ensure_validator_token_separators(source)
    assert "readEoln" not in fixed and "readSpace" not in fixed
    assert "inf.strict = false;" in fixed and "inf.strict = true" not in fixed
    assert "__gd_skipBlanks()" in fixed
