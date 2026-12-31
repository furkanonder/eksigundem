class EksiError(Exception):
    pass


class CloudflareError(EksiError):
    msg = "Cloudflare doğrulaması geçilemedi."

    def __init__(self) -> None:
        super().__init__(self.msg)


class ClearanceError(EksiError):
    pass
