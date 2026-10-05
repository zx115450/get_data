// checker template: construct_verify
// 适用：选手需要输出一个构造/方案，checker 只检查答案规则是否合法（AC / WA），不查格式。
// 使用方式：用 use_checker_template("construct_verify") 安装骨架，
//          然后 read_file("checker.cpp") 查看，再用 write_checker 替换 TODO 部分。

#include "testlib.h"
#include <bits/stdc++.h>

using namespace std;

int main(int argc, char *argv[]) {
    registerTestlibCmd(argc, argv);

    // inf: 题目输入
    // ouf: 选手输出
    // ans: 标程答案（仅作参考，不要直接字符串比对，除非题面明确要求）

    // ---- TODO: 按题面读取 inf 和 ouf 的格式 ----
    // 示例：
    // int n = inf.readInt(1, 100000, "n");
    // inf.readEoln();
    // ...

    // ---- TODO: 读取答案规则所需字段（多测要读满每一组）----
    // 每个 token 前 if (ouf.seekEof()) quitf(_wa, "missing token");
    // string s = ouf.readToken(); 数值 try { stoll/stod } catch (...) { quitf(_wa, "bad token"); }
    // 禁止 ouf.readInt / readLong / readDouble / readEoln / readSpace / readEof。
    // 所需字段读完后 while (!ouf.seekEof()) ouf.readToken(); 再 quitf(_ok) 或 quitf(_wa)。

    // ---- TODO: 检查 ouf 是否满足答案规则 ----
    // 例如：构造是否合法、代价是否最小、路径是否有效等。
    // 规则合法：quitf(_ok, "accepted");  // AC
    // 规则不合法：quitf(_wa, "...");      // WA

    // 默认占位：未替换 TODO 时必须失败，避免不读 ouf 就 _ok 触发 dirt/PE。
    quitf(_fail, "TODO: replace template placeholder");
}
