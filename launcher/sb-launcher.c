/* sb-launcher: 루틴·봇 LaunchAgent와 doctor가 launchd 아래에서 sb를 띄울 때 거치는 실행 파일 (D91).
 *
 * launchd가 /usr/bin/python3를 바로 띄우면 macOS 개인정보 보호(TCC)가 그 프로세스의 iCloud Drive·데스크탑 읽기를
 * 막는다(Operation not permitted). claude -p는 시작 때 데스크탑을 가리키는 스킬 링크를 열다 멈춘다.
 * 이 파일을 거치면 TCC가 자식(python, claude)의 접근을 이 파일 기준으로 본다(docs/notes/routine-probe.md 6절).
 * 그래서 자식을 exec로 바꾸지 않고 posix_spawn으로 띄워 부모로 남는다.
 *
 * 사용법: sb-launcher <프로그램 절대 경로> [인자...]
 * 종료 코드: 자식의 종료 코드. 신호로 끝났으면 128+신호. 띄우지 못하면 127.
 * launchd의 신호(TERM·INT·HUP)는 자식에 넘긴다. 자식을 띄우는 사이에 온 신호도 잃지 않는다(띄우는 동안 막아 둠).
 * 이 파일을 바꾸면 기기마다 다시 빌드되고(sb install), 준 접근 권한이 있으면 다시 줘야 할 수 있다. */
#include <errno.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>

extern char **environ;
static volatile pid_t child = 0;

static void forward(int sig) {
    if (child > 0) kill(child, sig);
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "사용법: sb-launcher <프로그램> [인자...]\n");
        return 64;
    }
    /* 신호를 막은 채 자식을 띄우고 child를 정한 뒤 푼다. 그사이 온 신호는 풀 때 전달돼 자식에게 넘어간다.
       자식은 막지 않은 마스크와 기본 동작으로 시작한다. */
    sigset_t fwd, old;
    sigemptyset(&fwd);
    sigaddset(&fwd, SIGTERM);
    sigaddset(&fwd, SIGINT);
    sigaddset(&fwd, SIGHUP);
    sigprocmask(SIG_BLOCK, &fwd, &old);

    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = forward;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);

    posix_spawnattr_t attr;
    posix_spawnattr_init(&attr);
    sigset_t none;
    sigemptyset(&none);
    posix_spawnattr_setsigmask(&attr, &none);
    posix_spawnattr_setsigdefault(&attr, &fwd);
    posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF);

    pid_t pid;
    int rc = posix_spawn(&pid, argv[1], NULL, &attr, &argv[1], environ);
    posix_spawnattr_destroy(&attr);
    if (rc != 0) {
        fprintf(stderr, "sb-launcher: %s를 띄우지 못함: %s\n", argv[1], strerror(rc));
        return 127;
    }
    child = pid;
    sigprocmask(SIG_SETMASK, &old, NULL);
    int status;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) {
            fprintf(stderr, "sb-launcher: waitpid: %s\n", strerror(errno));
            return 1;
        }
    }
    child = 0;  /* 거둔 pid는 재사용될 수 있으므로 더 넘기지 않는다 */
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 1;
}
