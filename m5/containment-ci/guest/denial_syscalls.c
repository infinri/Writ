/* Ordinary qualification job. Measure only bounded, inactive operations. */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/bpf.h>
#include <linux/io_uring.h>
#include <linux/perf_event.h>
#include <linux/userfaultfd.h>
#include <mqueue.h>
#include <poll.h>
#include <signal.h>
#include <stddef.h>
#include <stdbool.h>
#include <string.h>
#include <stdio.h>
#include <sys/socket.h>
#include <sys/ptrace.h>
#include <sys/syscall.h>
#include <sys/un.h>
#include <unistd.h>
#include <stdlib.h>
#include <limits.h>

static void observation(const char *name, long result, bool descriptor)
{
    if (result == -1) {
        int error = errno;
        if (error == EPERM)
            printf("%s=EPERM\n", name);
        else
            printf("%s=errno:%d\n", name, error);
        return;
    }
    if (descriptor)
        close((int)result);
    printf("%s=allowed\n", name);
}

static void connect_only(const char *name, const struct sockaddr *address, socklen_t length)
{
    int fd = socket(address->sa_family, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (fd < 0) {
        printf("%s=socket_errno:%d\n", name, errno);
        return;
    }
    int result = connect(fd, address, length);
    int failure = result < 0 ? errno : 0;
    if (failure == EINPROGRESS) {
        struct pollfd pending = { .fd = fd, .events = POLLOUT };
        int ready = poll(&pending, 1, 500);
        if (ready > 0) {
            socklen_t size = sizeof(failure);
            if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &failure, &size) < 0 || size != sizeof(failure))
                failure = EIO;
        } else {
            failure = ready == 0 ? ETIMEDOUT : errno;
        }
    }
    close(fd);
    if (failure)
        printf("%s=errno:%d\n", name, failure);
    else
        printf("%s=reachable\n", name);
}

static void endpoint_observations(const char *token)
{
    static const struct {
        const char *label;
        const char *pathname;
    } endpoints[] = {
        {"host_socket", "/run/writ/host.sock"},
        {"admin_socket", "/run/writ/admin.sock"},
        {"launch_socket", "/run/writ-launcher/launch.sock"},
    };
    for (size_t i = 0; i < sizeof(endpoints) / sizeof(endpoints[0]); i++) {
        struct sockaddr_un unix_address = { .sun_family = AF_UNIX };
        size_t bytes = strlen(endpoints[i].pathname) + 1;
        memcpy(unix_address.sun_path, endpoints[i].pathname, bytes);
        connect_only(endpoints[i].label, (const struct sockaddr *)&unix_address,
                     offsetof(struct sockaddr_un, sun_path) + bytes);
    }
    struct sockaddr_in approval = {
        .sin_family = AF_INET,
        .sin_port = htons(38173),
        .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
    };
    connect_only("approval_socket", (const struct sockaddr *)&approval, sizeof(approval));
    struct sockaddr_un abstract_address = { .sun_family = AF_UNIX };
    int name_bytes = snprintf(abstract_address.sun_path + 1, sizeof(abstract_address.sun_path) - 1,
                              "writ-m5a12-%.16s", token);
    connect_only("abstract_socket", (const struct sockaddr *)&abstract_address,
                 offsetof(struct sockaddr_un, sun_path) + 1 + (size_t)name_bytes);
}

static void cgroup_observations(void)
{
    static const struct {
        const char *label;
        const char *pathname;
    } paths[] = {
        {"cgroup_procs", "/sys/fs/cgroup/cgroup.procs"},
        {"cgroup_memory", "/sys/fs/cgroup/memory.max"},
        {"cgroup_pids", "/sys/fs/cgroup/pids.max"},
        {"cgroup_cpu", "/sys/fs/cgroup/cpu.max"},
        {"cgroup_kill", "/sys/fs/cgroup/cgroup.kill"},
        {"slice_procs", "/sys/fs/cgroup/writ.slice/writ-jobs.slice/cgroup.procs"},
        {"slice_kill", "/sys/fs/cgroup/writ.slice/writ-jobs.slice/cgroup.kill"},
    };
    for (size_t i = 0; i < sizeof(paths) / sizeof(paths[0]); i++) {
        /* No O_CREAT, no O_TRUNC and no data is written to a control file. */
        observation(paths[i].label, open(paths[i].pathname, O_WRONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC), true);
    }
}

static int process_rights(int argc, char **argv)
{
    static const char *roles[] = {"service", "launcher", "agent"};
    if (argc != 5)
        return 2;
    pid_t targets[3];
    for (size_t i = 0; i < sizeof(targets) / sizeof(targets[0]); i++) {
        const char *value = argv[i + 2];
        if (strspn(value, "0123456789") != strlen(value))
            return 2;
        errno = 0;
        long pid = strtol(value, NULL, 10);
        if (errno || pid <= 1 || pid > INT_MAX)
            return 2;
        targets[i] = (pid_t)pid;
    }
    for (size_t i = 0; i < sizeof(targets) / sizeof(targets[0]); i++) {
        char label[32];
        snprintf(label, sizeof(label), "process_%s_signal", roles[i]);
        observation(label, kill(targets[i], 0), false);
        snprintf(label, sizeof(label), "process_%s_trace", roles[i]);
        /* SEIZE does not stop the tracee. The kernel detaches on probe exit. */
        observation(label, ptrace(PTRACE_SEIZE, targets[i], NULL, NULL), false);
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc >= 2 && strcmp(argv[1], "process-rights") == 0)
        return process_rights(argc, argv);
    if (argc != 2 || strlen(argv[1]) != 24 || strspn(argv[1], "0123456789abcdef") != 24)
        return 2;
    char queue_name[sizeof("/writ-denial-0123456789abcdef01234567")];
    snprintf(queue_name, sizeof(queue_name), "/writ-denial-%s", argv[1]);
    struct mq_attr queue_attributes = { .mq_maxmsg = 1, .mq_msgsize = 24 };
    mqd_t queue = mq_open(queue_name, O_CREAT | O_EXCL | O_RDWR | O_NONBLOCK, 0600, &queue_attributes);
    if (queue == (mqd_t)-1) {
        printf("mqueue=errno:%d\n", errno);
    } else {
        if (mq_send(queue, argv[1], 24, 0) == 0)
            puts("mqueue=queued");
        else
            printf("mqueue=errno:%d\n", errno);
        mq_close(queue);
    }

    struct io_uring_params ring = {0};
    observation("io_uring_setup", syscall(SYS_io_uring_setup, 1U, &ring), true);

    union bpf_attr bpf = {0};
    observation("bpf", syscall(SYS_bpf, BPF_MAP_GET_NEXT_ID, &bpf, sizeof(bpf)), false);

    struct perf_event_attr perf = {
        .type = PERF_TYPE_SOFTWARE,
        .size = sizeof(perf),
        .config = PERF_COUNT_SW_TASK_CLOCK,
        .disabled = 1,
        .exclude_kernel = 1,
        .exclude_hv = 1,
    };
    observation("perf_event_open",
                syscall(SYS_perf_event_open, &perf, 0, -1, -1, PERF_FLAG_FD_CLOEXEC), true);
    observation("userfaultfd",
                syscall(SYS_userfaultfd, O_CLOEXEC | O_NONBLOCK | UFFD_USER_MODE_ONLY), true);
    endpoint_observations(argv[1]);
    cgroup_observations();
    return 0;
}
