# MCP Lab

[English](../../README.md) · [Русский](README.ru.md) · **Español** · [简体中文](README.zh-CN.md)

MCP Lab es una plataforma autónoma y autoalojada para agentes de desarrollo e
infraestructura. Reúne tareas, requisitos, navegación de código y verificaciones
aisladas en un único catálogo MCP.

## Inicio rápido

Se requieren Docker Engine con Compose y la versión fijada de `uv`. Configure
`MCP_LAB_REPOSITORY_URL` con la URL de un repositorio o fork de confianza.

```bash
git clone "$MCP_LAB_REPOSITORY_URL" mcp-lab
cd mcp-lab
./mcp-lab install
./mcp-lab status
```

La instalación prepara el estado, verifica las sumas de los componentes e inicia
Core y Broker. Conecte un cliente MCP de confianza por stdio mediante
`docker compose exec -T mcp mcp-lab server run`.

## Capacidades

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
