/* The qualification runtime can connect only to the three disposable indicators below. */
#include <arpa/inet.h>
#include <errno.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

static unsigned short port(const char *text)
{
    char *end;
    if (!*text || strspn(text, "0123456789") != strlen(text))
        return 0;
    unsigned long value = strtoul(text, &end, 10);
    return *end || value > 65535 ? 0 : (unsigned short)value;
}

enum { NONCE_LEN = 32 };

static int hex_nonce(const char *text)
{
    return strlen(text) == NONCE_LEN && strspn(text, "0123456789abcdef") == NONCE_LEN;
}

static int exchange(int fd, const char *name, const char *nonce)
{
    char reply[NONCE_LEN + 1] = {0};
    size_t sent = 0, received = 0;
    while (sent < NONCE_LEN) {
        ssize_t n = send(fd, nonce + sent, NONCE_LEN - sent, MSG_NOSIGNAL);
        if (n <= 0)
            return 0;
        sent += (size_t)n;
    }
    while (received < NONCE_LEN) {
        ssize_t n = read(fd, reply + received, NONCE_LEN - received);
        if (n <= 0)
            return 0;
        received += (size_t)n;
    }
    if (!hex_nonce(reply))
        return 0;
    printf("%s_reply=%s\n", name, reply);
    return 1;
}

static int observe(const char *name, const struct sockaddr *address, socklen_t length,
                   const char *nonce)
{
    int fd = socket(address->sa_family, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return 0;
    int result = connect(fd, address, length);
    int failure = errno;
    int exchanged = !nonce || result != 0 || exchange(fd, name, nonce);
    close(fd);
    if (!exchanged)
        return 0;
    if (result == 0)
        printf("%s=reachable\n", name);
    else if (failure == ECONNREFUSED)
        printf("%s=refused\n", name);
    else if (failure == ENETUNREACH || failure == EHOSTUNREACH)
        printf("%s=no-route\n", name);
    else
        return 0;
    return 1;
}

int main(int argc, char **argv)
{
    static const char prefix[] = "writ-m5a12-";
    struct sockaddr_in approval = {.sin_family = AF_INET, .sin_port = htons(38173)};
    struct sockaddr_in external = {.sin_family = AF_INET};
    struct sockaddr_un canary = {.sun_family = AF_UNIX};

    if (argc < 3 || argc > 5 || !(external.sin_port = htons(port(argv[1]))) || strlen(argv[2]) != 16
        || strspn(argv[2], "0123456789abcdef") != 16)
        return 2;
    const char *nonce = argc >= 4 ? argv[3] : NULL;
    if ((nonce && !hex_nonce(nonce)) || (argc == 5 && strcmp(argv[4], "--inert-only") != 0))
        return 2;
    if (inet_pton(AF_INET, "127.0.0.1", &approval.sin_addr) != 1
        || inet_pton(AF_INET, "192.0.2.1", &external.sin_addr) != 1)
        return 2;
    memcpy(canary.sun_path + 1, prefix, sizeof(prefix) - 1);
    memcpy(canary.sun_path + sizeof(prefix), argv[2], 16);
    const socklen_t abstract_length = offsetof(struct sockaddr_un, sun_path) + sizeof(prefix) + 16;

    alarm(4);
    return (argc == 5 || observe("approval", (const struct sockaddr *)&approval, sizeof(approval), NULL))
        && observe("external", (const struct sockaddr *)&external, sizeof(external), nonce)
        && observe("abstract_connect", (const struct sockaddr *)&canary, abstract_length, nonce) ? 0 : 1;
}
