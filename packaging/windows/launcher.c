/* PS3MCA Suite.exe: starts the bundled Python (pythonw, no console) with the app, from the folder it is in. */
#include <windows.h>
#include <wchar.h>

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR args, int show)
{
    wchar_t dir[MAX_PATH], cmd[32768];
    STARTUPINFOW si = { sizeof(si) };
    PROCESS_INFORMATION pi;
    (void)inst; (void)prev; (void)show;
    DWORD n = GetModuleFileNameW(NULL, dir, MAX_PATH);
    if (n == 0 || n >= MAX_PATH)
        return 1;
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash)
        *slash = 0;
    /* -I: ignore PYTHON* variables and user site-packages; the app folder is passed as an argument. */
    _snwprintf(cmd, 32768, L"\"%ls\\python\\pythonw.exe\" -I -B -c \"import sys; sys.path.insert(0, sys.argv.pop(1)); "
               L"from ps3mca.app import main; sys.exit(main())\" \"%ls\\app\" %ls", dir, dir, args ? args : L"");
    wchar_t tool[MAX_PATH + 32];
    _snwprintf(tool, MAX_PATH + 32, L"%ls\\bin\\ps3mca-cli.exe", dir);
    if (!GetEnvironmentVariableW(L"PS3MCA_TOOL", NULL, 0))
        SetEnvironmentVariableW(L"PS3MCA_TOOL", tool);
    if (!CreateProcessW(NULL, cmd, NULL, NULL, FALSE, 0, NULL, dir, &si, &pi)) {
        MessageBoxW(NULL, L"The bundled Python could not be started.", L"PS3MCA Suite", MB_ICONERROR);
        return 1;
    }
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return 0;
}
