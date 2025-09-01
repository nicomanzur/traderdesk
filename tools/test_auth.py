from app.brokers.projectx_api import ProjectXClient

px = ProjectXClient()
print("Intentando login en:", px.base_api)
print("Usuario:", px.user)
print("----")
print("Token (primeros 20):", (px.login_with_key() or "")[:20])
