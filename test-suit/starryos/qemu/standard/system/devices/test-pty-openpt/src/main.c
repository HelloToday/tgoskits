/*
 * Focused StarryOS PTY diagnostic: test /dev/ptmx open + grantpt/unlockpt.
 *
 * Nix uses open("/dev/ptmx") → grantpt() → unlockpt() → ptsname() → open(slave)
 * to create pseudo-terminals for builder processes. If any of these fail,
 * the builder process never starts.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <poll.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <signal.h>
#include <termios.h>
#include <unistd.h>

#define PASS(msg)  printf("PTY_PASS: %s\n", msg)
#define FAIL(msg)  printf("PTY_FAIL: %s (errno=%d: %s)\n", msg, errno, strerror(errno))
#define DIAG(msg)  printf("PTY_DIAG: %s\n", msg)

static int check_initial_termios(int slave)
{
    struct termios initial;
    if (tcgetattr(slave, &initial) != 0) {
        FAIL("read initial PTY settings");
        return 1;
    }
    if (initial.c_cc[VSTART] != 0x11 || initial.c_cc[VSTOP] != 0x13 ||
        initial.c_cc[VMIN] != 1 || initial.c_cc[VTIME] != 0) {
        printf("PTY_FAIL: initial VSTART=%u VSTOP=%u VMIN=%u VTIME=%u\n",
               initial.c_cc[VSTART], initial.c_cc[VSTOP],
               initial.c_cc[VMIN], initial.c_cc[VTIME]);
        return 1;
    }
    initial.c_lflag &= ~ICANON;
    if (tcsetattr(slave, TCSANOW, &initial) != 0 ||
        fcntl(slave, F_SETFL, O_NONBLOCK) != 0) {
        FAIL("use default VMIN after leaving canonical mode");
        return 1;
    }
    char byte;
    errno = 0;
    if (syscall(SYS_read, slave, &byte, 1) != -1 || errno != EAGAIN) {
        FAIL("default VMIN waits for input rather than returning EOF");
        return 1;
    }
    PASS("initial flow characters and raw-mode minimum match Linux");
    return 0;
}

/* Fill the queue without a reader, then verify every acknowledged byte. */
static int check_output_backpressure(int master, int slave)
{
    struct termios raw;
    unsigned char input[8192];
    unsigned char output[4096];
    size_t accepted = 0, received = 0;
    const size_t budget = 1024 * 1024;

    if (tcgetattr(slave, &raw) != 0)
        return 1;
    cfmakeraw(&raw);
    if (tcsetattr(slave, TCSANOW, &raw) != 0 ||
        fcntl(slave, F_SETFL, O_NONBLOCK) != 0 ||
        fcntl(master, F_SETFL, O_NONBLOCK) != 0)
        return 1;

    while (accepted < budget) {
        for (size_t i = 0; i < sizeof(input); i++)
            input[i] = (unsigned char)((accepted + i) % 251);
        ssize_t n = syscall(SYS_write, slave, input, sizeof(input));
        if (n < 0 && errno == EAGAIN)
            break;
        if (n <= 0)
            return 1;
        accepted += (size_t)n;
    }
    if (!accepted || accepted >= budget) {
        fprintf(stderr, "PTY writer never reported backpressure (accepted=%zu)\n", accepted);
        return 1;
    }

    struct pollfd readable = { .fd = master, .events = POLLIN };
    while (received < accepted && poll(&readable, 1, 2000) == 1) {
        ssize_t n = syscall(SYS_read, master, output, sizeof(output));
        if (n <= 0 || (size_t)n > accepted - received)
            return 1;
        for (ssize_t i = 0; i < n; i++)
            if (output[i] != (unsigned char)((received + (size_t)i) % 251))
                return 1;
        received += (size_t)n;
    }
    struct pollfd writable = { .fd = slave, .events = POLLOUT };
    if (received != accepted || poll(&writable, 1, 2000) != 1 ||
        !(writable.revents & POLLOUT) ||
        syscall(SYS_write, slave, "x", 1) != 1 ||
        poll(&readable, 1, 2000) != 1 ||
        syscall(SYS_read, master, output, 1) != 1 || output[0] != 'x')
        return 1;

    PASS("PTY returns backpressure and preserves acknowledged output");
    return 0;
}

/* The blocking writer must finish a vector larger than the PTY queue. */
static int check_blocking_output(int master, int slave)
{
    unsigned char input[16384], output[4096];
    for (size_t i = 0; i < sizeof(input); i++)
        input[i] = (unsigned char)(i % 251);

    if (fcntl(slave, F_SETFL, 0) != 0)
        return 1;
    pid_t writer = fork();
    if (writer < 0)
        return 1;
    if (writer == 0) {
        close(master);
        alarm(10);
        struct iovec halves[] = {
            { .iov_base = input, .iov_len = sizeof(input) / 2 },
            { .iov_base = input + sizeof(input) / 2, .iov_len = sizeof(input) / 2 },
        };
        _exit(syscall(SYS_writev, slave, halves, 2) == sizeof(input) ? 0 : 1);
    }

    size_t received = 0;
    struct pollfd readable = { .fd = master, .events = POLLIN };
    while (received < sizeof(input) && poll(&readable, 1, 3000) == 1) {
        ssize_t n = syscall(SYS_read, master, output, sizeof(output));
        if (n < 0 && errno == EAGAIN)
            continue;
        if (n <= 0 || (size_t)n > sizeof(input) - received ||
            memcmp(output, input + received, (size_t)n))
            break;
        received += (size_t)n;
    }

    if (received != sizeof(input))
        kill(writer, SIGKILL);
    int status;
    if (waitpid(writer, &status, 0) != writer || !WIFEXITED(status) ||
        WEXITSTATUS(status) != 0 || received != sizeof(input)) {
        fprintf(stderr, "PTY blocking writev received=%zu expected=%zu\n",
                received, sizeof(input));
        return 1;
    }
    PASS("PTY blocking writev resumes after the reader drains the queue");
    return 0;
}

int main(void)
{
    /* 1. Check if /dev/ptmx exists */
    struct stat st;
    if (stat("/dev/ptmx", &st) != 0) {
        FAIL("stat /dev/ptmx");
        printf("PTY_DIAG_COMPLETE\n");
        return 1;
    }
    if (!S_ISCHR(st.st_mode)) {
        printf("PTY_FAIL: /dev/ptmx is not a character device (mode=0%o)\n", st.st_mode);
        printf("PTY_DIAG_COMPLETE\n");
        return 1;
    }
    PASS("stat /dev/ptmx is char dev");

    /* 2. Open /dev/ptmx */
    int master = open("/dev/ptmx", O_RDWR | O_NOCTTY);
    if (master < 0) {
        FAIL("open /dev/ptmx O_RDWR|O_NOCTTY");
        /* Also try without O_NOCTTY */
        master = open("/dev/ptmx", O_RDWR);
        if (master >= 0) {
            DIAG("open /dev/ptmx O_RDWR succeeded (O_NOCTTY failed)");
        } else {
            printf("PTY_FAIL: open /dev/ptmx O_RDWR also failed (errno=%d: %s)\n",
                   errno, strerror(errno));
            printf("PTY_DIAG_COMPLETE\n");
            return 1;
        }
    }
    PASS("open /dev/ptmx");

    /* 3. grantpt() */
    if (grantpt(master) != 0) {
        FAIL("grantpt");
        close(master);
        printf("PTY_DIAG_COMPLETE\n");
        return 1;
    }
    PASS("grantpt");

    /* 4. unlockpt() */
    if (unlockpt(master) != 0) {
        FAIL("unlockpt");
        close(master);
        printf("PTY_DIAG_COMPLETE\n");
        return 1;
    }
    PASS("unlockpt");

    /* 5. ptsname() */
    char *slave_name = ptsname(master);
    if (slave_name == NULL) {
        FAIL("ptsname");
        close(master);
        printf("PTY_DIAG_COMPLETE\n");
        return 1;
    }
    printf("PTY_PASS: ptsname = %s\n", slave_name);

    /* 6. Open the slave */
    int slave = open(slave_name, O_RDWR | O_NOCTTY);
    if (slave < 0) {
        /* Try without O_NOCTTY */
        slave = open(slave_name, O_RDWR);
    }
    if (slave < 0) {
        FAIL("open slave pty");
        close(master);
        printf("PTY_DIAG_COMPLETE\n");
        return 1;
    }
    PASS("open slave pty");

    /* 7. Check /dev/pts/ directory */
    if (stat("/dev/pts/", &st) != 0) {
        DIAG("stat /dev/pts/ failed — devpts may not be mounted");
    } else {
        PASS("stat /dev/pts/ exists");
    }

    int settings_failed = check_initial_termios(slave) || check_output_backpressure(master, slave) ||
                          check_blocking_output(master, slave);
    close(slave);
    close(master);
    if (settings_failed) return 1;
    printf("PTY_ALL_PASSED\n");
    return 0;
}
