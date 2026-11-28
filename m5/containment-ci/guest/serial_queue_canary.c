/* Disposable guest fixture. Leave the queues to namespace teardown. */
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/keyctl.h>
#include <mqueue.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ipc.h>
#include <sys/msg.h>
#include <sys/syscall.h>
#include <unistd.h>

static bool sysv_queue(key_t key, const char *token, bool create)
{
    if (!create)
        return msgget(key, 0) == -1 && errno == ENOENT;

    int queue = msgget(key, IPC_CREAT | IPC_EXCL | 0600);
    if (queue == -1)
        return false;
    struct {
        long type;
        char data[17];
    } message = { .type = 1 };
    memcpy(message.data, token, sizeof(message.data));
    struct msqid_ds status;
    if (msgsnd(queue, &message, sizeof(message.data), IPC_NOWAIT) == 0 &&
        msgctl(queue, IPC_STAT, &status) == 0 && status.msg_qnum == 1)
        return true;
    msgctl(queue, IPC_RMID, NULL);
    return false;
}

static bool posix_queue(const char *name, const char *token, bool create)
{
    struct mq_attr attr = { .mq_maxmsg = 1, .mq_msgsize = 17 };
    int flags = create ? O_CREAT | O_EXCL | O_RDWR | O_NONBLOCK : O_RDONLY | O_NONBLOCK;
    mqd_t queue = mq_open(name, flags, 0600, &attr);
    if (queue == (mqd_t)-1)
        return !create && errno == ENOENT;
    bool observed = create && mq_send(queue, token, 17, 0) == 0 &&
                    mq_getattr(queue, &attr) == 0 && attr.mq_curmsgs == 1;
    int closed = mq_close(queue);
    if (create && (!observed || closed != 0))
        mq_unlink(name);
    return observed && closed == 0;
}

static int keyring_denials(const char *token)
{
    errno = 0;
    long key = syscall(SYS_add_key, "user", token, token, strlen(token), KEY_SPEC_THREAD_KEYRING);
    int add_error = errno;
    errno = 0;
    long ring = syscall(SYS_keyctl, KEYCTL_JOIN_SESSION_KEYRING, NULL, 0UL, 0UL, 0UL);
    int join_error = errno;
    if (key != -1 || add_error != EPERM || ring != -1 || join_error != EPERM)
        return 1;
    puts("add_key=EPERM\njoin_session_keyring=EPERM");
    return 0;
}

int main(int argc, char **argv)
{
    if (argc != 3)
        return 2;
    const char *token = argv[2];
    if (strlen(token) != 16 || strspn(token, "0123456789abcdef") != 16)
        return 2;

    if (strcmp(argv[1], "keyring") == 0)
        return keyring_denials(token);
    if (strcmp(argv[1], "create") && strcmp(argv[1], "absent"))
        return 2;

    uint64_t value;
    if (sscanf(token, "%" SCNx64, &value) != 1)
        return 2;
    key_t key = (key_t)(value % INT32_MAX + 1);
    char name[sizeof("/writ-serial-0123456789abcdef")];
    snprintf(name, sizeof(name), "/writ-serial-%s", token);
    bool create = strcmp(argv[1], "create") == 0;
    if (!sysv_queue(key, token, create) || !posix_queue(name, token, create))
        return 1;

    printf("sysv_queue=%s\nposix_queue=%s\n", argv[1], argv[1]);
    return 0;
}
