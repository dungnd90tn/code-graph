typedef struct { int value; } Record;

int valid(const Record *record) {
    return record->value > 0;
}

int check(const Record *record) {
    return valid(record);
}
