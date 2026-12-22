idf_component_register(SRCS "main.c" "Src/lcd.c" "Src/screenbox.c" "Src/panel_cfg.c" "Src/panel_net.c" "Src/qrcodegen.c"
                    INCLUDE_DIRS "." "Inc")
target_add_binary_data(${COMPONENT_LIB} "portal.html" TEXT)
