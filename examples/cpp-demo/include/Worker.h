#pragma once

namespace demo {
struct Base {
    virtual int run(int value) = 0;
};

class __declspec(dllexport) Worker : public Base {
public:
    int __stdcall run(int value) override;
};
}
