import { useCallback, useEffect, useState } from "react";
import { api, isLoggedIn, type Order, type Page } from "../api";
import { Link } from "../router";

export function Orders() {
  const [orders, setOrders] = useState<Order[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api<Page<Order>>("/orders?limit=50").then((page) => setOrders(page.items), (e: Error) => setError(e.message));
  }, []);

  useEffect(load, [load]);

  if (!isLoggedIn()) {
    return (
      <p>
        Please <Link to="/login">log in</Link> to see your orders.
      </p>
    );
  }

  const cancel = async (order: Order) => {
    try {
      await api(`/orders/${order.id}/cancel`, { method: "POST" });
      load();
    } catch (err) {
      setError((err as Error).message);
    }
  };

  return (
    <>
      <h1>My orders</h1>
      {error && <p className="error">{error}</p>}
      {orders?.length === 0 && <p className="muted">No orders yet.</p>}
      {orders?.map((order) => (
        <article key={order.id} className="card">
          <div className="row">
            <strong>Order {order.id.slice(0, 8)}</strong>
            <span className={`badge ${order.status}`}>{order.status}</span>
          </div>
          <p className="muted">{new Date(order.created_at).toLocaleString()}</p>
          <ul>
            {order.lines.map((line, index) => (
              <li key={index}>
                {line.quantity} x {line.item_name} @ ${line.unit_price}
              </li>
            ))}
          </ul>
          <div className="row">
            <strong>Total ${order.total}</strong>
            {order.status === "pending" && (
              <button className="secondary" onClick={() => cancel(order)}>
                Cancel
              </button>
            )}
          </div>
        </article>
      ))}
    </>
  );
}
