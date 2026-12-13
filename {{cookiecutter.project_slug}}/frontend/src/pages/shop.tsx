import { useCallback, useEffect, useState } from "react";
import { api, isLoggedIn, type Item, type Page } from "../api";
import { navigate } from "../router";

export function Shop() {
  const [items, setItems] = useState<Item[]>([]);
  const [search, setSearch] = useState("");
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);

  const load = useCallback(() => {
    const query = new URLSearchParams({ limit: "50" });
    if (search) query.set("search", search);
    api<Page<Item>>(`/items?${query}`).then((page) => setItems(page.items));
  }, [search]);

  useEffect(load, [load]);

  const order = async (item: Item) => {
    if (!isLoggedIn()) return navigate("/login");
    try {
      await api("/orders", { method: "POST", json: { lines: [{ item_id: item.id, quantity: 1 }] } });
      setMessage({ ok: true, text: `Ordered 1 x ${item.name}. Check your email for confirmation.` });
      load();
    } catch (err) {
      setMessage({ ok: false, text: (err as Error).message });
    }
  };

  return (
    <>
      <div className="row">
        <h1>Items</h1>
        <input
          className="search"
          placeholder="Search items"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      {message && <p className={message.ok ? "notice" : "error"}>{message.text}</p>}
      <div className="grid">
        {items.map((item) => (
          <article key={item.id} className="card">
            {item.image_url && <img src={item.image_url} alt="" />}
            <h2>{item.name}</h2>
            <p className="muted">{item.description}</p>
            <div className="row">
              <strong>${item.price}</strong>
              <span className="muted">{item.stock} in stock</span>
            </div>
            <button disabled={item.stock === 0} onClick={() => order(item)}>
              {item.stock === 0 ? "Sold out" : "Order one"}
            </button>
          </article>
        ))}
      </div>
      {items.length === 0 && <p className="muted">No items found.</p>}
    </>
  );
}
