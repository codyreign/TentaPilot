fn main() {
    println!("cargo:rerun-if-env-changed=TENTA_ICON");
    println!("cargo:rerun-if-env-changed=TENTA_CHANNEL");
    println!("cargo:rerun-if-env-changed=TENTA_EDITION");
    println!("cargo:rerun-if-env-changed=TENTA_PROFILE");
    let mut res = tauri_winres::WindowsResource::new();
    if let Ok(icon) = std::env::var("TENTA_ICON") {
        println!("cargo:rerun-if-changed={icon}");
        res.set_icon(&icon);
    }
    res.set("ProductName", "TentaPilot")
        .set("FileDescription", "TentaPilot")
        .set(
            "LegalCopyright",
            "© 2026 TentaPilot contributors and Freefall contributors · MIT",
        )
        .compile()
        .expect("Windows resources");
}
