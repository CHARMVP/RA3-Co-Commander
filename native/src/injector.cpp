#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <tlhelp32.h>
#include "pe_verify.hpp"
#include <iostream>
#include <string>
#include <vector>

namespace {

struct ProcInfo {
    DWORD pid = 0;
    std::string exe_path;
};

std::vector<ProcInfo> find_ra3_processes() {
    std::vector<ProcInfo> out;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return out;
    PROCESSENTRY32 pe{};
    pe.dwSize = sizeof(pe);
    if (Process32First(snap, &pe)) {
        do {
            if (_stricmp(pe.szExeFile, "ra3_1.12.game") == 0) {
                ProcInfo info{pe.th32ProcessID, ""};
                HANDLE h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pe.th32ProcessID);
                if (h) {
                    char path[MAX_PATH]{};
                    DWORD sz = MAX_PATH;
                    if (QueryFullProcessImageNameA(h, 0, path, &sz)) {
                        info.exe_path = path;
                    }
                    CloseHandle(h);
                }
                out.push_back(std::move(info));
            }
        } while (Process32Next(snap, &pe));
    }
    CloseHandle(snap);
    return out;
}

bool inject_dll(DWORD pid, const std::wstring& dll_full_path) {
    HANDLE hProc = OpenProcess(
        PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION |
        PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ,
        FALSE, pid);
    if (!hProc) {
        std::cerr << "OpenProcess failed: err=" << GetLastError() << "\n";
        return false;
    }
    const size_t bytes = (dll_full_path.size() + 1) * sizeof(wchar_t);
    void* remote = VirtualAllocEx(hProc, nullptr, bytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!remote) {
        CloseHandle(hProc);
        return false;
    }
    bool ok = false;
    if (WriteProcessMemory(hProc, remote, dll_full_path.c_str(), bytes, nullptr)) {
        HMODULE k32 = GetModuleHandleA("kernel32.dll");
        auto load_lib = reinterpret_cast<LPTHREAD_START_ROUTINE>(GetProcAddress(k32, "LoadLibraryW"));
        HANDLE hThread = CreateRemoteThread(hProc, nullptr, 0, load_lib, remote, 0, nullptr);
        if (hThread) {
            WaitForSingleObject(hThread, 5000);
            DWORD exit_code = 0;
            GetExitCodeThread(hThread, &exit_code);
            ok = (exit_code != 0);
            CloseHandle(hThread);
        }
    }
    VirtualFreeEx(hProc, remote, 0, MEM_RELEASE);
    CloseHandle(hProc);
    return ok;
}

}  // namespace

int main(int argc, char** argv) {
    std::string mode = "--check-only";
    std::string game_path;
    std::string dll_path = "ra3_co_commander.dll";

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--check-only" || a == "--inject") {
            mode = a;
        } else if (a == "--game" && i + 1 < argc) {
            game_path = argv[++i];
        } else if (a == "--dll" && i + 1 < argc) {
            dll_path = argv[++i];
        }
    }

    if (!game_path.empty() && mode == "--check-only") {
        auto vr = ra3cc::verify_file(game_path);
        std::cout << "[" << (vr.passed ? "PASS" : "FAIL") << "] " << game_path
                  << " build=" << vr.build_tag
                  << " checks=" << vr.checks.size() << "\n";
        if (!vr.error.empty()) std::cout << "  error=" << vr.error << "\n";
        return vr.passed ? 0 : 1;
    }

    auto procs = find_ra3_processes();
    if (procs.empty()) {
        std::cout << "No running ra3_1.12.game process found.\n";
        return 2;
    }
    if (procs.size() > 1) {
        std::cerr << "Multiple ra3_1.12.game processes detected (" << procs.size()
                  << "); refusing ambiguous injection.\n";
        return 3;
    }

    const auto& target = procs[0];
    if (target.exe_path.empty()) {
        std::cerr << "Unable to query executable path for PID " << target.pid << "\n";
        return 4;
    }
    auto vr = ra3cc::verify_file(target.exe_path);
    std::cout << "PID=" << target.pid << " path=" << target.exe_path
              << " verify=" << (vr.passed ? "PASS" : "FAIL")
              << " build=" << vr.build_tag << "\n";
    if (!vr.passed) {
        std::cerr << "Fail-closed: " << vr.error << "\n";
        return 1;
    }
    if (mode == "--check-only") return 0;

    wchar_t full_w[MAX_PATH]{};
    std::wstring dll_w(dll_path.begin(), dll_path.end());
    if (!GetFullPathNameW(dll_w.c_str(), MAX_PATH, full_w, nullptr)) {
        std::cerr << "Failed to resolve DLL path.\n";
        return 5;
    }
    if (!inject_dll(target.pid, full_w)) {
        std::cerr << "DLL injection failed.\n";
        return 6;
    }
    std::cout << "Injected " << dll_path << " into PID " << target.pid
              << " (pipe=\\\\.\\pipe\\RA3CoCommander." << target.pid << ")\n";
    return 0;
}
