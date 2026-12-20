import requests

URL = "http://localhost:8000"
parent_id = None


def call(method, path, body=None):
    """Returns the JSON reply, or prints the problem and returns None so the chat keeps going."""
    try:
        response = requests.request(method, URL + path, json=body)
        if response.ok:
            return response.json()
        print("Error:", response.text)
    except requests.RequestException as e:
        print("Error:", e)
    return None


while True:
    content = input("You: ")
    command, _, argument = content.strip().partition(" ")
    command, argument = command.lower(), argument.strip()

    if command == "exit" and not argument:
        break

    elif command == "/rollback":
        if argument:
            parent_id = argument
            print("Next message continues from", parent_id)
        else:
            print("Usage: /rollback <node_id>")

    elif command == "/branches":
        for tip in call("GET", "/branches") or []:
            print(tip["node_id"], tip["role"] + ":", tip["content"])

    elif command == "/branch":
        if call("POST", "/branch", {"node_id": parent_id}):
            print("Branch successful!")

    elif command == "/merge":
        # Branch A is where you are now, branch B is the id you pass in.
        pair = {"node_a": parent_id, "node_b": argument}
        preview = call("POST", "/merge/preview", pair)
        if not preview:
            continue
        print("\nBranch A (current):\n" + preview["summary_a"])
        print("\nBranch B:\n" + preview["summary_b"])
        print("\nComparison:\n" + preview["comparison"])
        choice = input("\nKeep a, b or both? (anything else cancels): ").strip().lower()
        if choice not in ("a", "b", "both"):
            print("Merge cancelled")
            continue
        note = input("Anything to decide or clarify? (enter to skip): ").strip() or None
        merged = call("POST", "/merge", {**pair, "choice": choice, "note": note})
        if merged:
            parent_id = merged["node_id"]
            print("Merged! id:", parent_id)

    else:
        data = call("POST", "/chat", {"content": content, "parent_id": parent_id})
        if data:
            parent_id = data["node_id"]
            print("Assistant:", data["reply"], "id:", parent_id)
