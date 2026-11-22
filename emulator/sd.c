/*
** SD-card emulator.
**
** 28-DEC-2016, B. Ulmann fecit
** 22-AUG-2022, sy2002 fixed SD card writing
** 22-NOV-2026, sy2002 errors like the hardware, 32-bit block addresses,
**              optional block log
**
** Block addresses are 32 bits wide (SDHC), the byte offset into the image is
** calculated with 64 bits.
**
** A read or a write of a block at or beyond the end of the attached image (or
** without an attached image) fails the way the SD card controller of the
** hardware reports a failed operation (vhdl/sdcard.vhd, vhdl/sd_spi.vhd):
**
** * Bit 14 of the CSR (error) is set and the busy bit is cleared.
** * The error register holds the state of the SPI state machine in the high
**   byte and the error code in the low byte: 0x2704 for a read (state
**   READ_BLOCK_FINISH, error token of the card after the read command: this
**   is what a real card returns for a block beyond its end) and 0x4E01 for a
**   write (state WRITE_BLOCK_FINISH, error response of the card to the write
**   command).
** * The controller stays in its error state until the reset command (CSR
**   opcode 0x0000): read and write commands are ignored until then, the
**   buffer keeps its content and nothing is written to the image.
**
** If the environment variable QNICE_SD_LOG names a file, every block command
** is appended to it as one line: "R <lba>" and "W <lba>" for a read and a
** write, "RERR <lba>" and "WERR <lba>" for a failed one, "IGN_R <lba>" and
** "IGN_W <lba>" for a command that was ignored in the error state and
** "RESET 00000000" for the reset command. <lba> is hexadecimal (8 digits).
*/

#define _FILE_OFFSET_BITS 64

#include "sd.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

#define VERBOSE

#define SD_CSR_ERROR    0x4000      /* bit 14: the last operation failed */
#define SD_CSR_TYPE_V2  0x2000      /* bits 13..12 = 10: card type SD V2 */
#define SD_ERR_READ     0x2704      /* READ_BLOCK_FINISH, data error token */
#define SD_ERR_WRITE    0x4E01      /* WRITE_BLOCK_FINISH, R1 error */

FILE *image = (FILE *) 0;

unsigned static int sd_addr_lo = 0, sd_addr_hi = 0, sd_data_pos = 0, sd_error = 0, sd_csr = 0;

static int sd_error_state = 0;                  /* 1 until the reset command */
static unsigned long long sd_image_size = 0;    /* size of the image in bytes */
static FILE *sd_log = (FILE *) 0;
static int sd_log_checked = 0;

unsigned char sd_data[SD_SECTOR_SIZE];

#ifdef DEBUG
void dump_sd_buffer()
{
    int i;

    for (i = 0; i < SD_SECTOR_SIZE; i++)
    {
        if (!(i % 16)) printf("\n");
        printf("%02x ", sd_data[i]);
    }
    printf("\n");
}
#endif

static void sd_log_block(const char *operation, unsigned long lba)
{
  if (!sd_log_checked)
  {
    char *filename = getenv("QNICE_SD_LOG");

    sd_log_checked = 1;
    if (filename && *filename && !(sd_log = fopen(filename, "a")))
      printf("Unable to open the SD-card log file >>%s<<!\n", filename);
  }

  if (sd_log)
  {
    fprintf(sd_log, "%s %08lX\n", operation, lba);
    fflush(sd_log);
  }
}

void sd_attach(char *filename)
{
#ifdef DEBUG
  printf("sd_init: Open >>%s<<\n", filename);
#endif

  if (image) /* If there is already an image attached, detach it first. */
    sd_detach();

  if (!(image = fopen(filename, "r+b")))
  {
    printf("Unable to attach SD-card image file >>%s<<!\n", filename);
    return;
  }

  if (fseeko(image, 0, SEEK_END) == 0)
    sd_image_size = (unsigned long long) ftello(image);
  else
    sd_image_size = 0;
}

void sd_detach()
{
  if (image)
  {
    fclose(image);
#ifdef DEBUG
    printf("sd_detach: fclose()\n");
#endif
  }
  image = 0;
  sd_image_size = 0;
  memset(sd_data, 0, SD_SECTOR_SIZE);
}

void sd_write_register(unsigned int address, unsigned int value)
{
  unsigned long lba;
  unsigned long long block_start_address;

#ifdef DEBUG
  printf("sd_write_register(%04X, %04X)\n", address & 0xffff, value & 0xffff);
#endif
  switch (address)
  {
    case SD_ADDR_LO:
      sd_addr_lo = value & 0xffff;
      break;
    case SD_ADDR_HI:
      sd_addr_hi = value & 0xffff;
      break;
    case SD_DATA_POS:
      sd_data_pos = value & 0xffff;
      break;
    case SD_DATA:
      sd_data[sd_data_pos & 0x01ff] = value & 0xffff;
      break;
    case SD_CSR:
      lba = ((unsigned long) (sd_addr_lo & 0xffff)) | (((unsigned long) (sd_addr_hi & 0xffff)) << 16);
      block_start_address = ((unsigned long long) lba) * SD_SECTOR_SIZE;

      if ((value & 0xffff) == 0) /* Reset: leave the error state. */
      {
        sd_error_state = 0;
        sd_error = 0;
        sd_log_block("RESET", 0);
      }
      else if ((value & 0xffff) == 1) /* Read 512 bytes from the block addressed by the current LBA. */
      {
        if (sd_error_state)
          sd_log_block("IGN_R", lba);
        else if (!image || block_start_address + SD_SECTOR_SIZE > sd_image_size)
        {
          sd_error_state = 1;
          sd_error = SD_ERR_READ;
          sd_log_block("RERR", lba);
        }
        else
        {
          fseeko(image, (off_t) block_start_address, SEEK_SET);
          fread(sd_data, SD_SECTOR_SIZE, 1, image);
          sd_log_block("R", lba);
        }
#ifdef DEBUG
        printf("SD: Read block %08lX.\n", lba);
        dump_sd_buffer();
#endif
      }
      else if ((value & 0xffff) == 2) /* Write 512 bytes to the block address by the current LBA. */
      {
#ifdef DEBUG
        printf("SD: Write block %08lX.\n", lba);
        dump_sd_buffer();
#endif
        if (sd_error_state)
          sd_log_block("IGN_W", lba);
        else if (!image || block_start_address + SD_SECTOR_SIZE > sd_image_size)
        {
          sd_error_state = 1;
          sd_error = SD_ERR_WRITE;
          sd_log_block("WERR", lba);
        }
        else
        {
          fseeko(image, (off_t) block_start_address, SEEK_SET);
          fwrite(sd_data, SD_SECTOR_SIZE, 1, image);
          fflush(image);
          sd_log_block("W", lba);
        }
      }
      break;
    default:
#ifdef VERBOSE
      printf("sd_write_register: attempt to write illegal register %04X <- %04X.\n", address & 0xffff, value & 0xffff);
#endif
  }
}

unsigned int sd_read_register(unsigned int address)
{
  unsigned int value = 0;

  switch (address)
  {
    case SD_ADDR_LO:
      value = sd_addr_lo;
      break;
    case SD_ADDR_HI:
      value = sd_addr_hi;
      break;
    case SD_DATA_POS:
      value = sd_data_pos;
      break;
    case SD_DATA:
      value = sd_data[sd_data_pos & 0x01ff];
#ifdef DEBUG
      printf("SD: Read from buffer [%05X]: %04X\n", sd_data_pos & 0x01ff, value);
#endif
      break;
    case SD_ERROR:
      value = sd_error & 0xffff;
      break;
    case SD_CSR: /* Never busy; card type SD V2; the error bit as described above. */
      value = SD_CSR_TYPE_V2 | (sd_error_state ? SD_CSR_ERROR : 0);
      break;
    default:
#ifdef VERBOSE
      printf("sd_read_register: attempt to read illegal register %04X.\n", address);
#endif
  }

#ifdef DEBUG
  printf("sd_read_register(%04X) -> %04X\n", address & 0xffff, value & 0xffff);
#endif

  return value & 0xffff;
}
