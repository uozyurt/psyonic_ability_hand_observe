// Optional CPython capture backend. Append the header and the original bytes
// in one writev, without allocating or concatenating a Python record.
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <cerrno>
#include <cstdint>
#include <ctime>
#include <sys/uio.h>

static PyObject* append(PyObject*, PyObject* args) {
    int fd;
    unsigned long long stream, start;
    char kind;
    const char* data;
    Py_ssize_t length;
    if (!PyArg_ParseTuple(args, "iKKcy#", &fd, &stream, &start, &kind, &data, &length))
        return nullptr;
    if (length > UINT32_MAX)
        return PyErr_Format(PyExc_OverflowError, "serial chunk too large");
    timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts))
        return PyErr_SetFromErrno(PyExc_OSError);
    const uint64_t end = ts.tv_sec * 1000000000ULL + ts.tv_nsec;
    unsigned char h[29];
    auto store = [&](int offset, uint64_t value, int size) {
        for (int i=0; i<size; ++i) h[offset+i] = (value >> (8*i)) & 255;
    };
    store(0, stream, 8);
    store(8, start ? start : end, 8);
    store(16, end, 8);
    h[24] = kind;
    store(25, length, 4);
    iovec parts[] = {{h, sizeof h}, {const_cast<char*>(data), size_t(length)}};
    ssize_t n;
    do { n = writev(fd, parts, 2); } while (n < 0 && errno == EINTR);
    if (n < 0) return PyErr_SetFromErrno(PyExc_OSError);
    if (size_t(n) != sizeof h + length)
        return PyErr_Format(PyExc_OSError, "short capture append");
    Py_RETURN_NONE;
}

static PyMethodDef methods[] = {{"append", append, METH_VARARGS, nullptr}, {}};
static PyModuleDef module = {PyModuleDef_HEAD_INIT, "_ah_capture", nullptr, -1, methods};
PyMODINIT_FUNC PyInit__ah_capture() { return PyModule_Create(&module); }
