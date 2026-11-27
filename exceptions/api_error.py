from discord import Interaction


class ApiError(Exception):
    def __init__(self, message: str, *, status_code: int | None = None, details: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.details = details

    def text(self) -> str:
        details_txt = f" Details: {self.details}" if self.details is not None else ""
        return f"{self.message}{details_txt}"

    async def send(self, interaction: Interaction) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(self.text(), ephemeral=True)
        else:
            await interaction.response.send_message(self.text(), ephemeral=True)
