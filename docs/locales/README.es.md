# MCP Lab

[English](../../README.md) · [Русский](README.ru.md) · **Español** · [简体中文](README.zh-CN.md)

MCP Lab es una plataforma autónoma y autoalojada para agentes de desarrollo e
infraestructura. Reúne tareas, requisitos, navegación de código y verificaciones
aisladas en un único catálogo MCP.

## Inicio rápido

Se necesitan Git, Docker Engine y Compose v2 en Linux. Asigne la URL de confianza a `MCP_LAB_REPOSITORY_URL`.

```bash
git clone "$MCP_LAB_REPOSITORY_URL" mcp-lab
cd mcp-lab
./mcp-lab install
docker compose ps
docker compose exec -T mcp mcp-lab server run --live-read-only
```

La instalación crea un registro SQLite vacío e inicia Core, Broker y el servicio
de integración. La aplicación usa Rust. Las pruebas comunes de CI se ejecutan sin Python.
El modo de lectura ofrece `lab_status`, `workspace_list`, `project_list`, `infrastructure_targets` y `dev_test_profiles`. Este último devuelve solo los identificadores de perfiles aprobados por el operador y el perfil predeterminado; rechaza una configuración ausente o inválida.
`infrastructure_targets` devuelve los permisos tipados del registro, excluye por defecto los destinos deshabilitados y no revela referencias a credenciales.
[`--live-workspace-read-only`](../../INSTALL.md#workspace-observer) añade consultas de metadatos de Beads y OpenSpec, recibos de migración y dependencias antes de retirar un registro.
Cada 30 segundos se combinan de 2 a 8 resultados aprobados del mismo proyecto.
El conjunto requiere pruebas y revisión propias.
[Plantilla de AGENTS.md](../templates/AGENTS.md).

## Funciones previstas

- Contexto del espacio de trabajo, dependencias y búsqueda de código verificada.
- Puntos de control y recuperación entre conversaciones.
- Beads, OpenSpec, Superpowers y Codebase Memory.
- Pruebas aisladas, revisión independiente y publicación del árbol Git verificado.
- Diagnóstico, copias de seguridad y actualizaciones confirmadas por el propietario.

## Guías

- [Instalación](../../INSTALL.md) y [inicio rápido](../../QUICKSTART.md)
- [Configuración](../../CONFIGURATION.md) y [actualización](../../UPGRADE.md)
- [Copias de seguridad](../../BACKUP_RESTORE.md) y [solución de problemas](../../TROUBLESHOOTING.md)
- [Arquitectura](../architecture.md), [navegación del agente](../agent-navigation.md) y [flujo de trabajo](../mcp-workflow.md)
- [Actualización desde una conexión privada](../self-update.md)
- [Cambios](../../CHANGELOG.md) y [hoja de ruta](../../ROADMAP.md)

La referencia técnica detallada está en inglés. Consulte
[contribuciones](../../CONTRIBUTING.md) y [seguridad](../../SECURITY.md).
Los mantenedores controlan las fusiones y las actualizaciones de producción.
