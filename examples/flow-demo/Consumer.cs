class ReceiptConsumer : IConsumer<OrderSaved> {
    public void Consume(ConsumeContext<OrderSaved> context) {
        PrintReceipt();
    }

    void PrintReceipt() {}
}
