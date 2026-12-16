/* Glint InvoiceDesk.exe
 * Starts the InvoiceDesk server in the background (no console window) if it is not already running,
 * then opens the app in its own program window (desktop.py). "--server" only starts the server (used at Windows start-up). */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <winsock2.h>
#include <shellapi.h>
#include <stdio.h>
#include <wchar.h>

static wchar_t dir[MAX_PATH];

static int read_port(void) {
    wchar_t ini[MAX_PATH];
    swprintf(ini, MAX_PATH, L"%ls\\config.ini", dir);
    int port = GetPrivateProfileIntW(L"server", L"port", 8080, ini);
    return (port > 0 && port < 65536) ? port : 8080;
}

static int server_up(int port) {
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == INVALID_SOCKET) return 0;
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET;
    a.sin_port = htons((u_short)port);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int ok = connect(s, (struct sockaddr *)&a, sizeof a) == 0;
    closesocket(s);
    return ok;
}

static void fail(const wchar_t *msg) {
    MessageBoxW(NULL, msg, L"Glint InvoiceDesk", MB_OK | MB_ICONERROR);
    ExitProcess(1);
}

static void start_server(int port) {
    wchar_t py[MAX_PATH], cmd[MAX_PATH * 3];
    swprintf(py, MAX_PATH, L"%ls\\venv\\Scripts\\pythonw.exe", dir);
    if (GetFileAttributesW(py) == INVALID_FILE_ATTRIBUTES)
        fail(L"InvoiceDesk is not fully installed (its Python components are missing).\n\n"
             L"Run the Glint InvoiceDesk installer again.");
    swprintf(cmd, MAX_PATH * 3, L"\"%ls\" \"%ls\\run.py\"", py, dir);
    STARTUPINFOW si = {sizeof si};
    PROCESS_INFORMATION pi;
    if (!CreateProcessW(NULL, cmd, NULL, NULL, FALSE, DETACHED_PROCESS | CREATE_NO_WINDOW, NULL, dir, &si, &pi))
        fail(L"Could not start the InvoiceDesk server.");
    CloseHandle(pi.hThread);
    for (int i = 0; i < 200; i++) {            /* first start loads Python: allow up to 60 s */
        if (server_up(port)) { CloseHandle(pi.hProcess); return; }
        if (WaitForSingleObject(pi.hProcess, 300) == WAIT_OBJECT_0) break;  /* server exited: config or port problem */
    }
    CloseHandle(pi.hProcess);
    wchar_t msg[MAX_PATH * 2];
    swprintf(msg, MAX_PATH * 2, L"The InvoiceDesk server did not start.\n\nDetails are in:\n%ls\\data\\server.log\n\n"
             L"Common cause: another program is using port %d (change [server] port in config.ini).", dir, port);
    fail(msg);
}

static void open_window(void) {
    /* InvoiceDesk's own program window (windows\\desktop.py, pages drawn by Windows' WebView2) */
    wchar_t cmd[MAX_PATH * 3];
    swprintf(cmd, MAX_PATH * 3, L"\"%ls\\venv\\Scripts\\pythonw.exe\" \"%ls\\windows\\desktop.py\"", dir, dir);
    STARTUPINFOW si = {sizeof si};
    PROCESS_INFORMATION pi;
    if (!CreateProcessW(NULL, cmd, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, dir, &si, &pi))
        fail(L"Could not open the InvoiceDesk window.");
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
}

int WINAPI wWinMain(HINSTANCE h, HINSTANCE p, LPWSTR cmdline, int show) {
    (void)h; (void)p; (void)show;
    GetModuleFileNameW(NULL, dir, MAX_PATH);
    *wcsrchr(dir, L'\\') = 0;
    WSADATA w;
    WSAStartup(MAKEWORD(2, 2), &w);
    int port = read_port();
    if (!server_up(port)) start_server(port);
    if (wcsstr(cmdline, L"--server") == NULL) open_window();
    WSACleanup();
    return 0;
}
