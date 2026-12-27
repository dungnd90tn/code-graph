export function checkout() {
    return fetch("/orders", {method: "POST"});
}
