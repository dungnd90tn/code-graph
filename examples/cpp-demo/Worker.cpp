#include "include/Worker.h"
#include <stddef.h>

static int __cdecl calculate(int value) {
    return value + 1;
}

int __stdcall demo::Worker::run(int value) {
    return calculate(value);
}

int WINAPI execute(int value) {
    demo::Worker worker;
    return worker.run(value);
}
