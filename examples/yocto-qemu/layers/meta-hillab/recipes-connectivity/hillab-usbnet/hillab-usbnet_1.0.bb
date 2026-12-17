SUMMARY = "USB network link to the HIL Lab bench host on the board's USB device port"
DESCRIPTION = "Sets the USB device port's role and starts a CDC NCM gadget with fixed MAC \
addresses, so the bench host reaches the board at a known IPv6 link-local address."
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "file://hl-usbnet file://hillab-usbnet.init"
S = "${UNPACKDIR}"

inherit update-rc.d
INITSCRIPT_NAME = "hillab-usbnet"
INITSCRIPT_PARAMS = "start 03 S ."

do_install() {
    install -D -m 0755 ${S}/hl-usbnet ${D}${sbindir}/hl-usbnet
    install -D -m 0755 ${S}/hillab-usbnet.init ${D}${sysconfdir}/init.d/hillab-usbnet
}

RDEPENDS:${PN} = "iproute2-ip"
