interface IOrders {
    void Save();
}

class Endpoint {
    public static void Submit(IOrders service) {
        service.Save();
    }
}

class Orders : IOrders {
    public void Save() {
        bus.Publish(new OrderSaved());
    }
}

class OrderSaved {}
